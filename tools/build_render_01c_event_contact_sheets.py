"""Contact sheets for human qualification audit of review-required dynamic OCR events."""
import json, math
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont
root=Path(r"D:\AI\AutoDub-qualification\RENDER-01C-QD")
manifest=json.loads((root/'source-qualification.json').read_text(encoding='utf-8'))
plan=json.loads((root/'dynamic-subtitle-region-plan.json').read_text(encoding='utf-8'))
frames=manifest['frames']; w=manifest['source_display_geometry']['width']; h=manifest['source_display_geometry']['height']
out=root/'dynamic-event-contact-sheets';out.mkdir(exist_ok=True)
cell_w,cell_h=270,500; cols,rows=4,5
events=plan['events']
for batch in range(math.ceil(len(events)/(cols*rows))):
 page=Image.new('RGB',(cols*cell_w,rows*cell_h),(12,18,28)); draw=ImageDraw.Draw(page)
 for offset,event in enumerate(events[batch*cols*rows:(batch+1)*cols*rows]):
  index=batch*cols*rows+offset; frame=min(frames,key=lambda item:abs(item['pts_us']-event['source_start_us']))
  array=np.load(root/'source-calibration-frames'/frame['filename'],allow_pickle=False)
  image=Image.fromarray(array.astype('uint8')).resize((cell_w,cell_h-38))
  d=ImageDraw.Draw(image); poly=[(int(x*cell_w/w),int(y*(cell_h-38)/h)) for x,y in event['polygon']]
  d.polygon(poly,outline=(40,255,90),width=3)
  x=offset%cols*cell_w;y=offset//cols*cell_h
  page.paste(image,(x,y)); draw.rectangle((x,y+cell_h-38,x+cell_w,y+cell_h),fill=(22,31,45))
  text=f"#{index+1} {event['source_start_us']/1e6:.2f}s · {event['recognized_source_text'][:18]}"
  draw.text((x+5,y+cell_h-28),text,fill=(232,239,248))
 name=out/f"dynamic-events-{batch+1:02d}.jpg";page.save(name,quality=90)
print(json.dumps({'event_count':len(events),'sheets':[x.name for x in sorted(out.glob('*.jpg'))]},ensure_ascii=False))
