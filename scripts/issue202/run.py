import asyncio, hashlib, importlib.metadata as md, json, os, sys
from pathlib import Path
import numpy as np

root=Path(os.environ['PROBE_DIR']); model=Path(os.environ.get('MODEL_PATH','/tmp/kv202-model'))
tag=os.environ.get('MODEL_TAG','torch')
fixture=json.loads((root/'fixture.json').read_text()); frozen=json.loads((root/'frozen.json').read_text())
labels=[]; texts=[]
for case in fixture['scenarios']:
 for i,row in enumerate(case['planned_calls'][2]['arguments']['assertions']):
  labels.append(case['scenario']+str(i)); texts.append(row['content'])
assert len(labels)==19 and len(set(texts))==19
ru=frozen['queries'][:12]
en=['What did I choose for finishing my workshop and why?','workshop acoustics panels','Who bought a folding bicycle, and why did I decide against one?','bicycle nowhere to store','Which backup service is currently selected and why?','Why did we previously choose Northbay, and what did we choose now?','What voltage is stated for the Xy7 connector?','What power supply does K7 definitely need?','Have I already booked the Maple hotel?','Which hotel is being considered, and why?','Which fragrance did I choose for the bedroom, and why?','Did I buy a bottle of cedar fragrance?']
gold=[['A0'],['A0'],['B0','B1'],['B1'],['C1'],['C0','C1'],['D2'],['D0'],['E1'],['E0'],['F2'],['F3']]
reference=json.loads((root/'reference.json').read_text()); refkeys=list(reference); alltext=texts+ru+en+refkeys

def digest(p):
 return hashlib.sha256(p.read_bytes()).hexdigest()

def stats(x,y):
 x=np.asarray(x,dtype=np.float64); y=np.asarray(y,dtype=np.float64)
 cos=np.sum(x*y,axis=1)/(np.linalg.norm(x,axis=1)*np.linalg.norm(y,axis=1))
 return {'paired_cos_min':float(cos.min()),'paired_cos_max':float(cos.max()),'max_abs_component_delta':float(np.max(np.abs(x-y)))}

if sys.argv[1]=='torch':
 from knowledge_vault.embeddings.providers import SentenceTransformerProvider
 p=SentenceTransformerProvider(str(model),384,allow_download=False)
 v=np.asarray(asyncio.run(p.embed(alltext)),dtype=np.float64); np.save('/tmp/kv202-'+tag+'.npy',v)
 print('TORCH_INFO',json.dumps({'versions':{n:md.version(n) for n in ['torch','sentence-transformers','transformers','tokenizers']},'max_seq_length':p._instance.max_seq_length,'model':str(p._instance),'snapshot':os.environ.get('MODEL_REV','bf3bf13ab40c3157080a7ab344c831b9ad18b5eb'),'model_sha256':digest(model/'model.safetensors'),'tokenizer_sha256':digest(model/'tokenizer.json')}),flush=True)
 if tag=='torch': assert digest(model/'model.safetensors')=='eaa086f0ffee582aeb45b36e34cdd1fe2d6de2bef61f8a559a1bbc9bd955917b'
elif sys.argv[1]=='onnx':
 import onnxruntime as ort
 from tokenizers import Tokenizer
 graph=model/'onnx/model.onnx'
 if not graph.exists(): print('ONNX_UNAVAILABLE graph absent',flush=True); sys.exit(0)
 t=Tokenizer.from_file(str(model/'tokenizer.json')); t.enable_padding(); t.enable_truncation(max_length=128)
 options=ort.SessionOptions(); options.intra_op_num_threads=3
 session=ort.InferenceSession(str(graph),sess_options=options,providers=['CPUExecutionProvider'])
 batch=t.encode_batch(alltext); mask=np.array([b.attention_mask for b in batch],dtype=np.int64)
 vals={'input_ids':np.array([b.ids for b in batch],dtype=np.int64),'attention_mask':mask,'token_type_ids':np.zeros_like(mask)}
 out=session.run(None,{k.name:vals[k.name] for k in session.get_inputs()})[0]; pooled=(out*mask[:,:,None]).sum(1)/mask.sum(1)[:,None]; v=pooled/np.linalg.norm(pooled,axis=1)[:,None]
 np.save('/tmp/kv202-onnx.npy',v)
 print('ONNX_INFO',json.dumps({'ort':md.version('onnxruntime'),'tokenizers':md.version('tokenizers'),'graph_sha256':digest(graph),'tokenizer_sha256':digest(model/'tokenizer.json'),'historical_graph_match':digest(graph)=='10f7a088420252b26caf819236ca2c9d2987afd0fc06fec7553b542a5655a05a','historical_tokenizer_match':digest(model/'tokenizer.json')=='2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8','pooling':'mean masked','truncation':128,'normalized':True,'provider':session.get_providers()}),flush=True)
else:
 for backend in ['torch','onnx','oldtorch']:
  path=Path('/tmp/kv202-'+backend+'.npy')
  if not path.exists(): continue
  v=np.load(path); assert v.shape==(49,384) and np.isfinite(v).all(); v=v/np.linalg.norm(v,axis=1)[:,None]
  print('REFERENCE',backend,json.dumps(stats(v[43:],list(reference.values()))),flush=True)
  for i,key in enumerate(refkeys): print('REFERENCE_ITEM',backend,key,json.dumps(stats(v[43+i:44+i],[reference[key]])),flush=True)
  for lang,start in [('ru',19),('en',31)]:
   hits=complete=0
   for i in range(12):
    sims=v[:19]@v[start+i]; order=np.argsort(-sims,kind='stable'); ranked=[labels[n] for n in order]; ranks={g:ranked.index(g)+1 for g in gold[i]}; hits+=any(x<=5 for x in ranks.values()); complete+=all(x<=5 for x in ranks.values())
    print('QUERY',backend,lang,i+1,json.dumps({'gold_ranks':ranks,'top5':ranked[:5]},ensure_ascii=False),flush=True)
   cos=v[start:start+12]@v[start:start+12].T; pair=cos[np.triu_indices(12,1)]; print('AGG',backend,lang,json.dumps({'hit5':hits,'complete5':complete,'n':12,'query_pair_cos_min':float(pair.min()),'query_pair_cos_median':float(np.median(pair)),'query_pair_cos_max':float(pair.max()),'D2_F2_query_cos':float(cos[6,10])}),flush=True)
  for label in ['A0','D2','F2']:
   i=labels.index(label); print('SELF',backend,label,int(np.argsort(-(v[:19]@v[i]),kind='stable').tolist().index(i)+1),flush=True)
 for a,b in [('torch','onnx'),('oldtorch','onnx'),('torch','oldtorch')]:
  if Path('/tmp/kv202-'+a+'.npy').exists() and Path('/tmp/kv202-'+b+'.npy').exists(): print('CROSS',a,b,json.dumps(stats(np.load('/tmp/kv202-'+a+'.npy'),np.load('/tmp/kv202-'+b+'.npy'))),flush=True)
