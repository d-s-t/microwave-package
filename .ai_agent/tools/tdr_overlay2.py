import csv,numpy as np,matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
runs=[('run_20261120_160349','long trace, with chip','#1a6fe8'),
      ('run_20261120_161548','long trace, no chip','#e0281c'),
      ('run_20261120_162927','long trace, no chip, via setback','#1a8a3a'),
      ('run_20261122_165146','long trace, no chip, no vias','#8a2be2')]
for style in ('steps','lines'):
    fig,ax=plt.subplots(figsize=(10,5.4))
    for r,l,c in runs:
        d=list(csv.DictReader(open(f'runs/{r}/tdr_2port/default_fit_profile.csv',encoding='utf-8-sig')))
        t=np.array([float(x['round_trip_ns']) for x in d]); z=np.array([float(x['z_profile_after_ohm']) for x in d])
        m=(t>=0.4)&(t<=0.8)
        if style=='steps': print(r,round(z[m].mean(),2),round(z[m].std(ddof=1),2),m.sum())
        if style=='steps': ax.step(t[m],z[m],where='mid',lw=1.8,color=c,label=f'{l}  {z[m].mean():.1f} ± {z[m].std(ddof=1):.1f} ohm')
        else: ax.plot(t[m],z[m],lw=1.8,color=c,label=f'{l}  {z[m].mean():.1f} ± {z[m].std(ddof=1):.1f} ohm')
    ax.set(xlim=(0.4,0.8),ylim=(40,65),xlabel='round-trip time (ns)',ylabel='impedance (ohm)')
    ax.set_title('TDR impedance profile, 0.4-0.8 ns (2-port fit, eps_eff 1.784)',fontsize=10)
    ax.grid(alpha=.3); ax.legend(fontsize=8,loc='upper right')
    fig.tight_layout(); fig.savefig(f'reports/images/tdr_compare_0p4_0p8ns_4runs_{style}.png',dpi=110)
