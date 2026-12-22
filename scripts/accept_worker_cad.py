#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Opt-in, five-job live acceptance through the normal Studiohand client.

No automatic senior or owner approvals, no changed settings, no live GUI edits.
Run from the paired client machine: python scripts/accept_worker_cad.py --model ID
"""
import argparse
import json
import math
import subprocess
import sys
import time
from pathlib import Path

CLIENT = Path(__file__).resolve().parents[1] / "client" / "client.py"


def probe(name, radius, height, at):
    return {"id":"Check_"+name,"op":"cylinder","radius":radius,"height":height,"at":at}


def cases():
    pi = math.pi
    return [
        ("axle_spacer", "Annular axle spacer OD 12mm, bore dia 3mm through, thickness 5mm, Z axis at origin.", [12,12,5], pi*(36-2.25)*5, [probe("Bore",1.5,7,[0,0,-1])]),
        ("sensor_plate", "24x14x3 mm box at origin with two dia 3mm Z through holes centered (4,7),(20,7).", [24,14,3], 24*14*3-2*pi*1.5**2*3, [probe("Left",1.5,5,[4,7,-1]),probe("Right",1.5,5,[20,7,-1])]),
        ("bearing_carrier", "Annular bearing carrier OD 20mm, bore dia 10mm through, thickness 8mm, Z axis at origin.", [20,20,8], pi*(100-25)*8, [probe("Bore",5,10,[0,0,-1])]),
        ("angle_bracket", "Fuse base 20x12x3 and flange 3x12x12 boxes both at origin. Dia 3mm vertical through hole at (14,6).", [20,12,12], 20*12*3+3*12*12-3*12*3-pi*1.5**2*3, [probe("Mount",1.5,5,[14,6,-1])]),
        ("flanged_hub", "Fuse concentric flange OD 16mm z=0..3 and hub OD 8mm z=2..10, dia 3mm Z through bore.", [16,16,10], pi*(64*3+16*7-2.25*10), [probe("Bore",1.5,12,[0,0,-1])]),
    ]


def acceptance(size, volume, probes):
    return {"parts":["Result"],"probes":probes,"checks":[{"op":"bounds","id":"Result","size":size,"tol":.05},
             {"op":"volume","id":"Result","min":volume-.01,"max":volume+.01},
             *[{"op":"empty","a":"Result","b":p["id"]} for p in probes]]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model",required=True)
    parser.add_argument("--project",default="worker-cad-acceptance")
    parser.add_argument("--job-timeout",type=int,default=300)
    parser.add_argument("--max-tokens",type=int,default=1400)
    parser.add_argument("--repeat",type=int,default=1,help="repeat five-case sequence for a soak test")
    a=parser.parse_args()
    def call(*args):
        r=subprocess.run([sys.executable,str(CLIENT),"--project",a.project,"worker",*args],capture_output=True,text=True,timeout=125)
        try: response=json.loads(r.stdout)
        except ValueError: raise RuntimeError(r.stderr[-1000:] or "No gateway receipt; check MCP/client connection and approvals") from None
        if response["status"]!="ok": raise RuntimeError(response.get("error","gateway refused request"))
        return response["result"]
    available=call("list")
    if a.model not in [m["id"] for m in available["workers"]]: raise RuntimeError("Model is not in provider discovery")
    passes=0
    for _ in range(a.repeat):
        jobs=[]
        for name, task, size, vol, probes in cases():
            job=call("submit","--model",a.model,"--cad","--accept",json.dumps(acceptance(size,vol,probes)),
                     "--prompt",task+" Final part ID Result AFTER all boolean operations, including bore cuts. Create your own hole-cutting primitives; Check_ IDs are reserved for independent verifier probes and must not appear in your plan. Include a simple bounds check. Correct any failed tool action and try again within the action budget. Then report actual results.",
                     "--max-tokens",str(a.max_tokens),"--max-steps","4","--job-timeout",str(a.job_timeout),"--reasoning-effort","none",
                     "--output",name+".txt","--why","CAD acceptance: "+name)
            jobs.append((name,job["id"])); print(name,job["id"],job["state"],flush=True)
        deadline=time.monotonic()+len(jobs)*(a.job_timeout+15)
        for name,jid in jobs:
            while True:
                result=call("result",jid)
                if result["state"] not in ("queued","running","executing","waiting_review","publishing"): break
                if result["state"]=="waiting_review": raise RuntimeError("unexpected senior review: "+jid)
                if time.monotonic()>deadline: raise RuntimeError("acceptance deadline; inspect or cancel owned jobs: "+str(jobs))
                time.sleep(3)
            artifact=result.get("cad_artifact",{})
            passed=result["state"]=="done" and artifact.get("valid") is True and artifact.get("reopened") is True and all(c["pass"] for c in artifact.get("checks",[])) and artifact.get("bytes",0)>0 and len(artifact.get("sha256",""))==64
            print(json.dumps({"case":name,"job":jid,"pass":passed,"report":result.get("text"),"error":result.get("error"),"artifact":artifact}),flush=True)
            if passed: passes+=1
    print(f"{passes}/{5*a.repeat} acceptance jobs passed",flush=True)
    return 0 if passes==5*a.repeat else 1

if __name__=="__main__": sys.exit(main())
