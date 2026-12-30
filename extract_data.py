import json, openpyxl, re
from pathlib import Path
src=Path(__file__).parent/'New organisation lingerie.xlsm'
wb=openpyxl.load_workbook(src,data_only=True,read_only=True)
ws=wb['Base Dotation']
rows=[]
for row in ws.iter_rows(min_row=12,values_only=True):
    barcode, _, service, code, label, *days = (list(row)+[None]*12)[:12]
    if barcode is None or not service or not code: continue
    rows.append({'barcode':str(int(barcode)) if isinstance(barcode,(int,float)) else str(barcode).strip(),
      'service':str(service).strip(), 'article_code':str(code).strip(), 'article_name':str(label or '').strip(),
      'dotations':[int(x or 0) for x in days[:7]]})
Path(__file__).parent.joinpath('data/base_dotation.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
print(f'{len(rows)} associations importées')
