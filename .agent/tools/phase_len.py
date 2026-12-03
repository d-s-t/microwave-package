import sys,numpy as np
p=sys.argv[1]; f=[];ph=[]
for l in open(p):
    if l.startswith(('!','#')) or not l.strip(): continue
    t=l.split(); f.append(float(t[0])); ph.append(float(t[4]))
f=np.array(f); u=np.unwrap(np.radians(ph))
if f[0]<1e6: f=f*1e9
m=(f>=0.5e9)&(f<=5e9); s=np.polyfit(f[m],u[m],1)[0]; tau=-s/(2*np.pi)
print(round(299.792458*tau/np.sqrt(1.7838)*1e3 if False else 299792458*tau/np.sqrt(1.7838)*1e3,1), f[0], len(f))
