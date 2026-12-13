"""Capture detector scores for calibration boxes omitted by the PaddleOCR combined API."""
import argparse
import json
import time
from pathlib import Path
import numpy as np
from paddleocr import TextDetection

parser=argparse.ArgumentParser(); parser.add_argument('--input',type=Path,required=True); parser.add_argument('--models',type=Path,required=True); parser.add_argument('--output',type=Path,required=True); parser.add_argument('--all',action='store_true'); a=parser.parse_args()
data=json.loads(a.input.read_text(encoding='utf-8')); benchmark=json.loads((a.output/'real-project-ocr-benchmark.json').read_text(encoding='utf-8'))
cal_end=benchmark['calibration']['calibration_end_us']; start=benchmark['calibration']['first_accepted_speech_start_us']
frames=data['frames'] if a.all else [f for f in data['frames'] if start<=f['pts_us']<=cal_end]
det=TextDetection(model_name='PP-OCRv5_mobile_det',model_dir=str(a.models/'PP-OCRv5_mobile_det_infer'),device='cpu',limit_side_len=736,limit_type='min')
result=[]; began=time.perf_counter()
for f in frames:
 image=np.load(a.input.parent/'source-calibration-frames'/f['filename'],allow_pickle=False)
 prediction=next(iter(det.predict(image))).json['res']
 result.append({'filename':f['filename'],'dt_polys':prediction.get('dt_polys') or [],'dt_scores':[float(x) for x in prediction.get('dt_scores',[]) or []]})
(a.output/('all-detection-scores.json' if a.all else 'calibration-detection-scores.json')).write_text(json.dumps({'frame_count':len(result),'elapsed_seconds':time.perf_counter()-began,'frames':result},ensure_ascii=False),encoding='utf-8')
print(json.dumps({'frame_count':len(result),'elapsed_seconds':time.perf_counter()-began}))
