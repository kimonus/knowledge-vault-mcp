import json,sys
a=json.load(open(sys.argv[1]));b=json.load(open(sys.argv[2]))
print('records',a['records'])
for x,y in zip(a['identifier'],b['identifier']): print(f"{str(x['rank']):>5} -> {str(y['rank']):>3} {x['support']:>8}->{y['support']:<8} {x['query']}")
for k,d in (('before',a),('after',b)):
    r=[i['rank'] for i in d['identifier']]
    print(k,'top1',sum(v==1 for v in r),'top5',sum(v is not None and v<=5 for v in r),'of',len(r))
diff=[q for q in a['ordinary'] if a['ordinary'][q]!=b['ordinary'][q]]
print('ordinary queries',len(a['ordinary']),'changed',diff)
for q in a['ambiguous']:
    print('AMB',q)
    for n,d in (('before',a),('after',b)): print('  ',n,d['ambiguous'][q][0],[(t[:45],m) for t,m in d['ambiguous'][q][1][:3]])
for k in ('latency_small','latency_20k'): print(k,'\n before',a[k],'\n after ',b[k])
for n,p in b.get('plans',{}).items(): print(n); print('\n'.join(p))

if 'pools' in a:
    grown=[q for q in a['pools'] if b['pools'][q]['candidates']>a['pools'][q]['candidates']]
    used=[q for q in a['pools'] if b['pools'][q]['exact_added']]
    print('pool: queries',len(a['pools']),'grown',grown,'used exact channel',len(used),'max added',max(p['exact_added'] for p in b['pools'].values()),
          'total before',sum(p['candidates'] for p in a['pools'].values()),'after',sum(p['candidates'] for p in b['pools'].values()))
    same=[q for q in a['ordinary'] if [x[:2] for x in a['ordinary'][q][1]]!=[x[:2] for x in b['ordinary'][q][1]] or a['ordinary'][q][0]!=b['ordinary'][q][0]]
    print('ordinary order/label/support changed (score values ignored):',same)
