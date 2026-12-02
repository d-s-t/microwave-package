import csv,numpy as np,matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
runs=['run_20261120_160349','run_20261120_161548','run_20261120_162927','run_20261122_165146']
lab={'run_20261122_165146':'run_20261122_165146 (no vias)'}
fig,ax=plt.subplots(figsize=(9,5))
for r in runs:
    d=list(csv.DictReader(open(f'runs/{r}/tdr_2port/default_fit_profile.csv',encoding='utf-8-sig')))
    t=np.array([float(x['round_trip_ns']) for x in d]); z=np.array([float(x['z_profile_after_ohm']) for x in d])
    m=(t>=0.4)&(t<=0.8); print(r,round(z[m].mean(),2),m.sum())
    ax.plot(t[m],z[m],lw=1.8,label=f'{lab.get(r,r)}  mean {z[m].mean():.1f} Ω')
ax.set(xlabel='round-trip time (ns)',ylabel='impedance (Ω)',title='TDR impedance, 0.4-0.8 ns'); ax.grid(alpha=.3); ax.legend(fontsize=8)
fig.tight_layout(); fig.savefig('reports/images/tdr_compare_0p4_0p8ns_4runs.png',dpi=150)
