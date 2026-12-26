import os, json, hashlib, sys, importlib.metadata as md
from pathlib import Path
import numpy as np
root=Path(os.environ['PROBE_DIR']); model=Path('/tmp/kv202-historical')
fixture=json.loads((root/'fixture.json').read_text()); frozen=json.loads((root/'frozen.json').read_text())
texts=[r['content'] for c in fixture['scenarios'] for r in c['planned_calls'][2]['arguments']['assertions']]
texts+=frozen['queries'][:12]+['What did I choose for finishing my workshop and why?','workshop acoustics panels','Who bought a folding bicycle, and why did I decide against one?','bicycle nowhere to store','Which backup service is currently selected and why?','Why did we previously choose Northbay, and what did we choose now?','What voltage is stated for the Xy7 connector?','What power supply does K7 definitely need?','Have I already booked the Maple hotel?','Which hotel is being considered, and why?','Which fragrance did I choose for the bedroom, and why?','Did I buy a bottle of cedar fragrance?']+list(json.loads((root/'reference.json').read_text()))
assert len(texts)==49
expected={'onnx/model.onnx':'10f7a088420252b26caf819236ca2c9d2987afd0fc06fec7553b542a5655a05a','tokenizer.json':'2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8','model.safetensors':'eaa086f0ffee582aeb45b36e34cdd1fe2d6de2bef61f8a559a1bbc9bd955917b'}
for p,h in expected.items():
 actual=hashlib.sha256((model/p).read_bytes()).hexdigest(); print('SHA256',p,actual,flush=True); assert actual==h
keys=['input_ids','attention_mask','token_type_ids']
def pool(h,m):
 p=(h*m[:,:,None]).sum(1)/m.sum(1)[:,None]; return p/np.linalg.norm(p,axis=1)[:,None]
def stats(a,b):
 a=np.asarray(a,dtype=np.float64); b=np.asarray(b,dtype=np.float64); assert a.shape==b.shape
 a=a.reshape(-1,a.shape[-1]); b=b.reshape(-1,b.shape[-1]); co=(a*b).sum(-1)/(np.linalg.norm(a,axis=-1)*np.linalg.norm(b,axis=-1)); return {'shape':list(a.shape),'max_abs':float(np.max(np.abs(a-b))),'cos_min':float(co.min()),'cos_median':float(np.median(co)),'allclose_1e-4':bool(np.allclose(a,b,rtol=1e-4,atol=1e-4))}
mode=sys.argv[1]
if mode=='st':
 import torch
 from knowledge_vault.embeddings.providers import SentenceTransformerProvider
 p=SentenceTransformerProvider(str(model),384,allow_download=False); st=p._load(); st.eval()
 tok=st.tokenize(texts); t={k:tok.get(k,torch.zeros_like(tok['input_ids'])).cpu().numpy().astype(np.int64) for k in keys}
 np.savez('/tmp/st203.npz',**t)
 actual=st.encode(texts,normalize_embeddings=True,show_progress_bar=False,convert_to_numpy=True,device='cpu'); np.save('/tmp/st-encode203.npy',actual)
 print('ST_INFO',json.dumps({'versions':{n:md.version(n) for n in ['torch','sentence-transformers','transformers','tokenizers']},'max_seq_length':st.max_seq_length,'tokenizer_class':str(type(st.tokenizer)),'special_tokens':st.tokenizer.special_tokens_map,'special_ids':st.tokenizer.all_special_ids,'unk_id':st.tokenizer.unk_token_id,'training':st.training,'shape':list(t['input_ids'].shape),'encode_shape':list(actual.shape),'config':(model/'config.json').read_text(),'tokenizer_config':(model/'tokenizer_config.json').read_text(),'pooling_config':(model/'1_Pooling/config.json').read_text()}),flush=True)
elif mode=='onnx':
 import onnxruntime as ort
 from tokenizers import Tokenizer
 t=Tokenizer.from_file(str(model/'tokenizer.json')); t.enable_padding(); t.enable_truncation(max_length=128)
 batch=t.encode_batch(texts); m=np.array([b.attention_mask for b in batch],dtype=np.int64)
 old={'input_ids':np.array([b.ids for b in batch],dtype=np.int64),'attention_mask':m,'token_type_ids':np.zeros_like(m)}
 np.savez('/tmp/old203.npz',**old)
 print('OLD_INFO',json.dumps({'versions':{n:md.version(n) for n in ['onnxruntime','tokenizers','numpy']},'shape':list(m.shape),'special_token_counts':sum(sum(b.special_tokens_mask) for b in batch),'unknown_id':t.token_to_id('[UNK]'),'unknown_count':sum(b.ids.count(t.token_to_id('[UNK]')) for b in batch),'truncation':t.truncation,'padding':t.padding}),flush=True)
 session=ort.InferenceSession(str(model/'onnx/model.onnx'),providers=['CPUExecutionProvider']); print('ORT_IO',[(x.name,x.shape,x.type) for x in session.get_inputs()],[(x.name,x.shape,x.type) for x in session.get_outputs()],flush=True)
 for name in ['st','old']:
  x=np.load('/tmp/'+name+'203.npz'); vals={k:x[k] for k in keys}; out=session.run(None,{i.name:vals[i.name] for i in session.get_inputs()})[0]; np.save('/tmp/ort-'+name+'203.npy',out); print('ORT',name,list(out.shape),str(out.dtype),flush=True)
elif mode=='compare':
 import torch
 from knowledge_vault.embeddings.providers import SentenceTransformerProvider
 p=SentenceTransformerProvider(str(model),384,allow_download=False); st=p._load(); st.eval(); encoder=st[0].auto_model; encoder.eval()
 a=np.load('/tmp/st203.npz'); b=np.load('/tmp/old203.npz')
 print('TOLERANCE rtol=1e-4 atol=1e-4; CPU float32; comparisons on unmasked tokens',flush=True)
 for k in keys:
  print('TOK',k,'shapes',a[k].shape,b[k].shape,'exact',np.array_equal(a[k],b[k]),flush=True)
 for i in range(len(texts)):
  av=[a[k][i][a['attention_mask'][i].astype(bool)].tolist() for k in keys]; bv=[b[k][i][b['attention_mask'][i].astype(bool)].tolist() for k in keys]
  if av!=bv: print('TOK_DIFF',i,json.dumps({'st':av,'old':bv},ensure_ascii=False),flush=True)
 print('ST_UNK_COUNT',int((a['input_ids']==st.tokenizer.unk_token_id).sum()),'ST_SPECIAL_COUNT',int(np.isin(a['input_ids'],st.tokenizer.all_special_ids).sum()),'ST_UNMASKED_LENGTHS',a['attention_mask'].sum(1).tolist(),'OLD_UNMASKED_LENGTHS',b['attention_mask'].sum(1).tolist(),flush=True)
 for name,x in [('st',a),('old',b)]:
  vals={k:torch.from_numpy(x[k]) for k in keys}; mask=x['attention_mask'].astype(bool)
  with torch.no_grad(): h=encoder(**vals).last_hidden_state.cpu().numpy()
  o=np.load('/tmp/ort-'+name+'203.npy'); assert h.shape==o.shape and h.shape[-1]==384
  print('HIDDEN',name,json.dumps(stats(h[mask],o[mask])),flush=True)
  ph=pool(h,x['attention_mask']); po=pool(o,x['attention_mask']); print('POOLED',name,json.dumps(stats(ph,po)),flush=True)
  if name=='st': print('ST_ACTUAL_VS_MANUAL',json.dumps(stats(np.load('/tmp/st-encode203.npy'),ph)),flush=True)
  if name=='old':
   actual=(o*x['attention_mask'][:,:,None]).sum(1)/x['attention_mask'].sum(1)[:,None]; actual=actual/np.linalg.norm(actual,axis=1)[:,None]
   print('HISTORICAL_ACTUAL_VS_MANUAL',json.dumps(stats(actual,po)),flush=True)
else: raise ValueError(mode)
