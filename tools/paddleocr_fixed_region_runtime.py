"""Measure corrected Fixed search-ROI detect-only work on authorized qualification frames."""
import argparse,json,time
from pathlib import Path
import numpy as np
from paddleocr import TextDetection
parser=argparse.ArgumentParser();parser.add_argument('--input',type=Path,required=True);parser.add_argument('--models',type=Path,required=True);parser.add_argument('--output',type=Path,required=True);a=parser.parse_args()
src=json.loads(a.input.read_text(encoding='utf-8'));bench=json.loads((a.output/'real-project-ocr-benchmark.json').read_text(encoding='utf-8'));plan=json.loads((a.output/'fixed-subtitle-region-plan.json').read_text(encoding='utf-8'))
roi=plan['search_roi'];w=src['source_display_geometry']['width'];h=src['source_display_geometry']['height'];x0,y0,x1,y1=[int(round(v*d)) for v,d in zip((roi['left'],roi['top'],roi['right'],roi['bottom']),(w,h,w,h))]
cal_end=bench['calibration']['calibration_end_us'];frames=[f for f in src['frames'] if f['pts_us']>cal_end]
det=TextDetection(model_name='PP-OCRv5_mobile_det',model_dir=str(a.models/'PP-OCRv5_mobile_det_infer'),device='cpu',limit_side_len=736,limit_type='min')
results=[];t=time.perf_counter();inference=0;full_safety=0;safety_total=0
for index,f in enumerate(frames):
 image=np.load(a.input.parent/'source-calibration-frames'/f['filename'],allow_pickle=False)
 crop=image[y0:y1,x0:x1]
 start=time.perf_counter();out=next(iter(det.predict(crop))).json['res'];elapsed=time.perf_counter()-start;inference+=elapsed
 polys=out.get('dt_polys') or [];scores=out.get('dt_scores') or []
 results.append({'filename':f['filename'],'pts_us':f['pts_us'],'elapsed_seconds':elapsed,'box_count':len(polys),'boxes':[[[float(x+x0),float(y+y0)] for x,y in poly] for poly in polys],'scores':[float(v) for v in scores]})
 # Deterministic sparse whole-frame safety sample: every 20th frame of the remainder.
 if index%20==0:
  start=time.perf_counter();safety=next(iter(det.predict(image))).json['res'];safety_total+=time.perf_counter()-start;full_safety+=1
wall=time.perf_counter()-t
report={'qualification':'Fixed-region detector-only runtime; no auto approval; source inspected read-only',
 'search_roi_normalized':[roi['left'],roi['top'],roi['right'],roi['bottom']],
 'search_roi_pixels':[x0,y0,x1,y1],'initial_full_ocr_frames':bench['calibration']['full_ocr_frame_count'],
 'detection_only_frames':len(results),'detection_only_box_count':sum(x['box_count'] for x in results),
 'detection_only_inference_seconds':inference,'detection_only_wall_seconds':wall,
 'sparse_full_frame_safety_checks':full_safety,'sparse_full_frame_safety_seconds':safety_total,
 'observed_total_wall_seconds':bench['timing']['fixed_full_recognition_seconds']+wall+safety_total,
 'total_seconds':time.perf_counter()-t}
(a.output/'fixed-region-detection-observations.json').write_text(json.dumps(results,ensure_ascii=False),encoding='utf-8')
(a.output/'fixed-region-runtime-refined.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(report,ensure_ascii=False))
