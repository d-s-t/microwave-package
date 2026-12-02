#!/bin/bash
# wait until the two C1 refine parts have finished their AEDT model build (or stopped), then post N2 and N3
cd /d/microwave-package
for i in $(seq 1 180); do
  ok=1
  for r in run_20261025_142208_fine1 run_20261025_142208_fine2; do
    st=$(python -c "
import json
s=json.load(open('runs/$r/state.json')); c=s['combos'].get('default',{})
print(s.get('stage'), c.get('model_status'))")
    case "$st" in
      generating_and_queuing*|created*) ok=0;;
    esac
  done
  [ $ok = 1 ] && break
  sleep 10
done
date
python .ai_agent/tools/post_refines.py N2 N3
