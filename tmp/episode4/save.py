import json,sys
from pathlib import Path
from copy import copy
import openpyxl
from app.services.shot_book_import import parse_shot_book
t,o,m,*tabs=json.loads(Path('tmp/episode4/data.json').read_text('utf8'));w=openpyxl.load_workbook(t)
for i,v in enumerate(m,3):w.worksheets[0].cell(i,2,v)
for s,rows in zip(w.worksheets[1:],tabs):
 for i,row in enumerate(rows,2):
  for j,v in enumerate(row,1):
   c=s.cell(i,j);c.value=v;c._style=copy(s.cell(2,j)._style)
  s.row_dimensions[i].height=65 if s.title=='分镜' else 34
w.save(o);p=Path(o);_,tables=parse_shot_book(p.read_bytes(),p.name);print([(k.__name__,len(v)) for k,v in tables.items()])
w=openpyxl.load_workbook(o,read_only=True)
assert list(w.worksheets[1].values)[1:]==list(map(tuple,tabs[0]))
assert [r[1] for r in tabs[2]]==[r[0] for r in tabs[0]]
