import json, numpy as np, matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
rows=[json.loads(l) for l in open("chip_gap_study/results.jsonl",encoding="utf-8")]
rows=[r for r in rows if r["tag"]=="base"]
depths=sorted({r["depth"] for r in rows})
fig,(a,b)=plt.subplots(1,2,figsize=(11,4.4))
cols=plt.cm.viridis(np.linspace(0,0.9,len(depths)))
gaps50=[]
for c,d in zip(cols,depths):
    rr=sorted([r for r in rows if r["depth"]==d],key=lambda r:r["gap"])
    g=np.array([r["gap"]*1000 for r in rr]); z=np.array([r["mean_ohm"] for r in rr])
    k,m=np.polyfit(g,z,1); g50=(50-m)/k; gaps50.append(g50)
    a.plot(g,z,"o",color=c); xs=np.linspace(95,145,2); a.plot(xs,k*xs+m,"-",color=c,label=f"{d:g} mm")
a.axhline(50,color="gray",ls="--",lw=1); a.axvline(119.03,color="red",ls=":",lw=1,label="code gap 119 µm")
a.set_xlabel("CPW gap (µm)"); a.set_ylabel("mean Z over frequency (Ω)"); a.set_title("Z vs gap, per pedestal depth"); a.legend(fontsize=8)
b.plot(depths,gaps50,"o-",color="#1f77b4"); b.axhline(119.03,color="red",ls=":",lw=1,label="code gap 119 µm")
for d,g in zip(depths,gaps50): b.annotate(f"{g:.1f}",(d,g),textcoords="offset points",xytext=(0,7),ha="center",fontsize=8)
b.set_xlabel("pedestal depth (mm)"); b.set_ylabel("gap for 50 Ω (µm)"); b.set_title("Gap giving 50 Ω vs depth"); b.legend(fontsize=8)
fig.suptitle("Die-CPW gap check (uniform air slab; square/circle not modelled)")
fig.tight_layout(); fig.savefig("chip_gap_study/gap_vs_depth.png",dpi=150)
print(gaps50)
