"""Batch independent FLUX.3 Klein Euler/CFG 1 shots without mixing their conditioning."""
import gc
import logging
import time

import comfy.sample
import nodes
from comfy.ldm.flux.layers import timestep_embedding
import torch
from comfy.ldm.modules.attention import attention_pytorch


class FluxPair:
    CATEGORY = "TubeAiFolw"
    RETURN_TYPES = ("LATENT", "LATENT")
    SUFFIXES = "ab"
    FUNCTION = "sample"

    @classmethod
    def INPUT_TYPES(cls):
        inputs = {"model": ("MODEL",), "latent": ("LATENT",),
                  "steps": ("INT", {"min": 1, "max": 10000})}
        for suffix in cls.SUFFIXES:
            inputs["positive_" + suffix] = ("CONDITIONING",)
            inputs["negative_" + suffix] = ("CONDITIONING",)
            inputs["seed_" + suffix] = ("INT", {"min": 0, "max": 2**64 - 1})
        return {"required": inputs}

    def sample(self, model, latent, steps, **kwargs):
        pairs = [(kwargs["positive_" + s], kwargs["negative_" + s], kwargs["seed_" + s])
                 for s in self.SUFFIXES]
        # Reference layouts can differ even when the input graphs match.
        groups = {}
        for index, (pos, _, _) in enumerate(pairs):
            shape = tuple(tuple(r.shape) for r in pos[0][1].get("reference_latents", []))
            groups.setdefault(shape, []).append(index)
        outputs = [None] * len(pairs)
        for shape, pending in groups.items():
            limit = len(pending)
            while pending:
                free, total = torch.cuda.mem_get_info()
                # Reserve space for VAE decode. Scale the working set by joint sequence length.
                tokens = latent["samples"].shape[-2] * latent["samples"].shape[-1]
                tokens += sum(s[-2] * s[-1] for s in shape) + max(pairs[i][0][0][0].size(1) for i in pending)
                available = free - min(4 << 30, total // 5)
                capacity = max(1, available // (tokens * 160 * 1024))
                ids = pending[:min(limit, capacity)]
                rows = [pairs[i] for i in ids]
                try:
                    if len(ids) == 1:
                        pos, neg, seed = rows[0]
                        result = nodes.common_ksampler(model, seed, steps, 1., "euler", "simple", pos, neg, latent)
                    else:
                        result = self._sample(model, latent, steps, rows, shape)
                except torch.cuda.OutOfMemoryError:
                    if len(ids) == 1:
                        raise
                    limit = len(ids) // 2
                    logging.warning("TubeAiFolw Flux OOM, retry width=%d", limit)
                else:
                    for i, value in zip(ids, result, strict=True):
                        outputs[i] = value
                    del pending[:len(ids)]
                    continue
                # Release the exception traceback before retrying the unfinished rows.
                gc.collect()
                torch.cuda.empty_cache()
        return tuple(outputs)

    @staticmethod
    def _sample(model, latent, steps, pairs, shape):
        size = len(pairs)
        start = time.monotonic()
        flux = model.model.diffusion_model
        if not flux.flow_map:
            raise ValueError("Expected FLUX.3 Klein flow map")
        patched = model.clone()
        visits = [0, 0]
        lengths = [pos[0][0].size(1) for pos, _, _ in pairs]
        width = max(lengths)
        logging.info("TubeAiFolw Flux size=%d tokens=%s references=%d", size, lengths, len(shape))
        dtype = model.model.get_dtype_inference()
        encoded = []

        def forward(apply, args):
            x, cond = args["input"], args["c"].copy()
            if x.shape[0] != size or args["cond_or_uncond"] != [0]:
                raise RuntimeError("Expected one CFG 1 group")
            opts = cond["transformer_options"].copy()
            if not encoded:
                for pos, _, _ in pairs:
                    text, meta = pos[0]
                    refs = [model.model.process_latent_in(r).to(x.device, dtype)
                            for r in meta.get("reference_latents", [])]
                    encoded.append((text.to(x.device, dtype), refs or None))
            # Flow map conditioning changes with the target sigma at each step.
            sigmas = opts["sample_sigmas"]
            t = model.model.model_sampling.timestep(args["timestep"]).float()
            index = int((sigmas - t[0]).abs().argmin())
            target = sigmas[min(index + 1, len(sigmas) - 1)].reshape(1).to(x.device, dtype)
            vec = flux.ref_time_in(timestep_embedding(target, 256))
            if min(lengths) == width:
                # The early text and reference blocks can also share a forward pass.
                texts = torch.cat([text for text, _ in encoded])
                refs = [torch.cat([r[i] for _, r in encoded]) for i in range(len(shape))]
                txt, ref = flux.preprocess_conds(texts, refs or None, vec, opts)
                cond["txt_states"] = txt
                if shape:
                    cond["ref_states"] = ref
            else:
                states = [flux.preprocess_conds(text, refs, vec, opts) for text, refs in encoded]
                cond["txt_states"] = torch.cat([torch.nn.functional.pad(state[0], (0, 0, 0, width - n))
                                             for state, n in zip(states, lengths)])
                if shape:
                    cond["ref_states"] = torch.cat([state[1] for state in states])
            if shape:
                cond["ref_shapes"] = [s[-2:] for s in shape]
            if min(lengths) != width:
                prefix = x.size(-1) * x.size(-2) + sum(s[-2] * s[-1] for s in shape)
                valid = torch.tensor(lengths, device=x.device) + prefix
                mask = (torch.arange(prefix + width, device=x.device)[None, :] < valid[:, None])[:, None, None, :]

                def attention(original, q, k, v, heads, **options):
                    if k.size(1) != mask.size(-1):
                        return original(q, k, v, heads, **options)
                    visits[1] += 1
                    return attention_pytorch(q, k, v, heads, mask=mask, **options)

                opts["optimized_attention_override"] = attention
            visits[0] += 1
            cond["transformer_options"] = opts
            result = apply(x, args["timestep"], **cond)
            if min(lengths) != width and not visits[1]:
                raise RuntimeError("Missing FLUX.3 joint attention mask")
            return result

        patched.set_model_unet_function_wrapper(forward)
        base = comfy.sample.fix_empty_latent_channels(model, latent["samples"])
        noise = torch.cat([comfy.sample.prepare_noise(base, seed) for _, _, seed in pairs])
        pos, neg, seed = pairs[0]
        samples = comfy.sample.sample(patched, noise, steps, 1., "euler", "simple", pos, neg,
                                      torch.cat([base] * size), seed=seed)
        if samples.size(0) != size or visits[0] != steps:
            raise RuntimeError("Incomplete FLUX.3 batch")
        logging.info("TubeAiFolw Flux size=%d steps=%d masked_blocks=%d seconds=%.3f",
                     size, *visits, time.monotonic() - start)
        return tuple({"samples": s} for s in samples.chunk(size))


NODE_CLASS_MAPPINGS = {"TubeAiFolwFluxPairV1": FluxPair}

for width in range(3, 9):
    name = f"TubeAiFolwFluxBatchV2x{width}"
    NODE_CLASS_MAPPINGS[name] = type(name, (FluxPair,), {
        "SUFFIXES": "abcdefgh"[:width], "RETURN_TYPES": ("LATENT",) * width,
    })
