import sys; sys.path[:0]=['tools','out/tmp/rouge']
import inject,traceback,vita_convert as vc,pc_model
from look import load
pc=inject.inject(load('localcharacters/amy/amy')); r=next(x for x in pc if x.type==vc.MODEL_TYPE and b'amyrose_meshes' in x.payload)
try: vc.convert_model(pc_model.pc_to_vita(r),character=True); print('fine')
except Exception: traceback.print_exc()
