import fs from "node:fs/promises";
import { FileBlob,SpreadsheetFile } from "@oai/artifact-tool";
const [t,o,m,...rows]=JSON.parse(await fs.readFile(new URL("data.json",import.meta.url),"utf8"));
const w=await SpreadsheetFile.importXlsx(await FileBlob.load(t));
w.worksheets.items[0].getRange("B3:B9").values=m.map(x=>[x]);
for(let i=0;i<rows.length;i++){const a=rows[i];w.worksheets.items[i+1].getRangeByIndexes(1,0,a.length,a[0].length).values=a;}
await (await SpreadsheetFile.exportXlsx(w)).save(o);
