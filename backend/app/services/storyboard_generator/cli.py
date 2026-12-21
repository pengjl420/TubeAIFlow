from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from app.config import (
    DEFAULT_DEEPSEEK_FLASH_MODEL,
    DEFAULT_DEEPSEEK_PRO_MODEL,
    DEFAULT_STORYBOARD_TEMPLATE_PATH,
    get_settings,
)
from app.services.storyboard_generator.models import load_stage1_master, plan_batches
from app.services.storyboard_generator.pipeline import GenerationOptions, run_stage2_and_stage3


def _resolve_input_path(raw: str) -> Path:
    candidate = Path(raw).expanduser()
    if candidate.is_file():
        return candidate.resolve()
    import_dir = get_settings().workspace_dir.expanduser().resolve() / "stage1_imports"
    in_import_dir = import_dir / raw
    if in_import_dir.is_file():
        return in_import_dir.resolve()
    raise FileNotFoundError(f"找不到输入文件：{raw}（也未在 {import_dir} 中找到）")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.services.storyboard_generator.cli",
        description="TubeAiFolw Stage 2 & 3 分镜提示词批量生成工具（DeepSeek V4 Pro / Flash）",
    )
    parser.add_argument(
        "--input",
        "-i",
        required=True,
        help="stage1_master.json 文件路径，或位于 workspace/stage1_imports/ 下的文件名",
    )
    parser.add_argument("--srt", help="可选：原始 .srt 文件路径（用于填充项目表 source_name 与 source_sha256）")
    parser.add_argument("--title", help="可选：覆盖项目标题 project_title")
    parser.add_argument(
        "--template",
        default=str(DEFAULT_STORYBOARD_TEMPLATE_PATH),
        help=f"8-Sheet Excel 模板路径（默认：{DEFAULT_STORYBOARD_TEMPLATE_PATH.name}）",
    )
    parser.add_argument("--work-dir", help="断点与批次 JSON 目录（默认：workspace/stage1_imports/outputs/<stem>/work）")
    parser.add_argument("--output", "-o", help="输出 .xlsx 路径（默认：workspace/stage1_imports/outputs/<stem>/<stem>_TubeAiFolw.xlsx）")
    parser.add_argument(
        "--routing",
        choices=["hybrid", "all_pro", "all_flash"],
        default="hybrid",
        help="模型路由策略：hybrid=前3分钟HERO_HOOK+修复用Pro其余用Flash（默认）",
    )
    parser.add_argument("--batch-size", type=int, default=15, help="每批镜头数上限（默认 15）")
    parser.add_argument("--concurrency", type=int, default=1, help="并发请求数（默认 1）")
    parser.add_argument("--max-batches", type=int, default=None, help="仅执行前 N 批（适合快速冒烟测试）")
    parser.add_argument("--max-repair-rounds", type=int, default=2, help="单批 QA 失败后的最大修复轮数（默认 2）")
    parser.add_argument("--no-resume", action="store_true", help="忽略已有批次断点，全部重新生成")
    parser.add_argument("--api-key", help="可选：覆盖 DeepSeek API Key（默认读取系统设置或 DEEPSEEK_API_KEY）")
    parser.add_argument("--base-url", help="可选：覆盖 DeepSeek API 地址（默认读取系统设置）")
    parser.add_argument("--pro-model", help=f"可选：覆盖 Pro 模型（默认系统设置或 {DEFAULT_DEEPSEEK_PRO_MODEL}）")
    parser.add_argument("--flash-model", help=f"可选：覆盖 Flash 模型（默认系统设置或 {DEFAULT_DEEPSEEK_FLASH_MODEL}）")
    parser.add_argument("--dry-run", action="store_true", help="仅解析 stage1_master.json 并输出批次路由计划，不调用接口")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    settings = get_settings()
    input_path = _resolve_input_path(args.input)
    default_out_dir = settings.workspace_dir.expanduser().resolve() / "stage1_imports" / "outputs" / input_path.stem
    work_dir = Path(args.work_dir).expanduser().resolve() if args.work_dir else (default_out_dir / "work")
    output_xlsx = (
        Path(args.output).expanduser().resolve()
        if args.output
        else (default_out_dir / f"{input_path.stem}_TubeAiFolw.xlsx")
    )

    pro_model = (args.pro_model or settings.deepseek_pro_model or DEFAULT_DEEPSEEK_PRO_MODEL).strip()
    flash_model = (args.flash_model or settings.deepseek_flash_model or DEFAULT_DEEPSEEK_FLASH_MODEL).strip()

    if args.dry_run:
        master = load_stage1_master(input_path)
        batches = plan_batches(master, batch_size=args.batch_size, routing_mode=args.routing)
        meta = master.resolved_project_metadata(
            project_title=args.title,
            srt_path=Path(args.srt).expanduser().resolve() if args.srt else None,
        )
        print(f"文件: {input_path}")
        print(f"项目标题: {meta['project_title']}")
        print(f"统计: {len(master.shots)} 镜 / {len(master.cues)} 字幕 / {len(master.assets)} 资产 / {master.hero_count} HERO_HOOK")
        print(f"路由: {args.routing} | Pro={pro_model} | Flash={flash_model}")
        print(f"批次总数: {len(batches)} (Pro={sum(1 for b in batches if b.tier == 'pro')}, Flash={sum(1 for b in batches if b.tier == 'flash')})")
        for batch in batches:
            model = pro_model if batch.tier == "pro" else flash_model
            print(
                f"  - {batch.batch_id}: {batch.first_shot_id}..{batch.last_shot_id} "
                f"({len(batch.shots):2d} 镜, refs={len(batch.referenced_assets(master)):2d}) "
                f"-> {batch.tier.upper():5s} ({model}) | {' / '.join(batch.sequence_titles)}"
            )
        return 0

    api_key = args.api_key or os.environ.get("DEEPSEEK_API_KEY") or settings.deepseek_api_key
    options = GenerationOptions(
        routing_mode=args.routing,
        batch_size=args.batch_size,
        concurrency=args.concurrency,
        max_repair_rounds=args.max_repair_rounds,
        resume=not args.no_resume,
        max_batches=args.max_batches,
        project_title=args.title,
        srt_path=Path(args.srt).expanduser().resolve() if args.srt else None,
        template_path=Path(args.template).expanduser().resolve(),
        api_key=api_key,
        base_url=args.base_url or os.environ.get("DEEPSEEK_BASE_URL") or settings.deepseek_base_url,
        pro_model=pro_model,
        flash_model=flash_model,
    )

    result = run_stage2_and_stage3(
        input_path,
        work_dir=work_dir,
        output_xlsx=output_xlsx,
        options=options,
        on_progress=print,
    )

    print("\n=== 生成汇总 ===")
    print(f"进度: {result.authored_shots}/{result.total_shots} 镜 ({result.completed_batches}/{result.total_batches} 批)")
    print(f"Pro  tokens: {result.pro_usage.to_dict()}")
    print(f"Flash tokens: {result.flash_usage.to_dict()}")
    print(f"QA: errors={result.error_count}, warnings={result.warning_count}")
    if result.output_xlsx:
        verdict = "READY FOR IMPORT" if result.ready_for_import else "NOT READY FOR IMPORT (has errors)"
        print(f"输出文件: {result.output_xlsx}")
        print(f"结论: {verdict}")
    else:
        print(f"当前为部分批次测试（max_batches={args.max_batches}），已保存断点至 {result.work_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
