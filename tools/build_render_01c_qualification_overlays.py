"""Render review overlays and side-by-side frame evidence outside the Project."""
import json
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw

root=Path(r"D:\AI\AutoDub-qualification\RENDER-01C-QD")
source=json.loads((root/'source-qualification.json').read_text(encoding='utf-8'))
ocr=json.loads((root/'real-project-ocr-observations.json').read_text(encoding='utf-8'))
plan=json.loads((root/'fixed-subtitle-region-plan.json').read_text(encoding='utf-8'))
width=source['source_display_geometry']['width']; height=source['source_display_geometry']['height']
metadata=dict(plan.get('calibration_metadata') or {})
mask=[float(v) for v in metadata['mask_rect_px'].split(',')] if metadata.get('mask_rect_px') else None
roi=plan.get('search_roi')
roi_px=[roi['left']*width,roi['top']*height,roi['right']*width,roi['bottom']*height] if roi else None
frames=source['frames']; selected=[]
for item in frames:
 rec=ocr[item['filename']]
 if rec['rec_texts'] and item not in selected: selected.append(item)
 if len(selected)>=2: break
if len(selected)<2: selected=frames[:2]
out=root/'before-after-evidence'; out.mkdir(exist_ok=True)
for i,item in enumerate(selected):
 raw=Image.fromarray(np.load(root/'source-calibration-frames'/item['filename'],allow_pickle=False).astype('uint8'))
 overlay=raw.copy(); d=ImageDraw.Draw(overlay)
 for poly,text in zip(ocr[item['filename']]['dt_polys'],ocr[item['filename']]['rec_texts']):
  pts=[(int(x),int(y)) for x,y in poly]; d.polygon(pts,outline=(30,255,60),width=4); d.text((pts[0][0],max(0,pts[0][1]-22)),text,fill=(255,240,30),stroke_width=1,stroke_fill=(0,0,0))
 if roi_px: d.rectangle(tuple(map(int,roi_px)),outline=(60,150,255),width=5)
 if mask: d.rectangle(tuple(map(int,mask)),outline=(255,65,75),width=5)
 before=raw.resize((540,960)); after=overlay.resize((540,960)); comparison=Image.new('RGB',(1080,960),(17,23,32)); comparison.paste(before,(0,0)); comparison.paste(after,(540,0))
 labels=ImageDraw.Draw(comparison); labels.rectangle((0,0,190,32),fill=(15,24,36)); labels.text((8,8),'SOURCE FRAME',fill='white'); labels.rectangle((540,0,780,32),fill=(15,24,36)); labels.text((548,8),'OCR / ROI / MASK',fill='white')
 name=f"frame-{item['pts_us']:010d}us-before-after.jpg"; comparison.save(out/name,quality=92)
print(json.dumps({'overlays':[x.name for x in out.iterdir()],'mask_px':mask,'roi_normalized':roi},ensure_ascii=False))
