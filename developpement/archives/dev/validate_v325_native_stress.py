from __future__ import annotations

import argparse, concurrent.futures, hashlib, json, os
from pathlib import Path
import sys
import numpy as np

P=argparse.ArgumentParser()
P.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
P.add_argument('--library',type=Path,default=None)
P.add_argument('--report',type=Path)
A=P.parse_args(); ROOT=A.root.resolve(); sys.path.insert(0,str(ROOT/'src'))
from cutdeck import __version__
from cutdeck.core.transition_package import TransitionPackageRegistry
from cutdeck.engines.transition_runtime.compositor import NativeLibraryCompositor
from cutdeck.engines.transition_runtime.creative_compositor import CreativeGraphCompositor

if __version__!='0.4.5.32.7': raise AssertionError(__version__)
lib=A.library
if lib is None:
    if os.name=='nt': lib=ROOT/'resources/native/cutdeck_transition_compositor.dll'
    else: lib=ROOT/'build/libcutdeck_transition_compositor.so'
lib=lib.resolve()
if not lib.is_file(): raise RuntimeError(f'Bibliothèque native absente: {lib}')
primitive=NativeLibraryCompositor(lib)
if primitive.capabilities.abi_version!=8: raise AssertionError('ABI != 8')
renderer=CreativeGraphCompositor(primitive)
registry=TransitionPackageRegistry((ROOT/'resources/transition_packages',)); packages=registry.packages()
if registry.errors or len(packages)!=43: raise AssertionError(f'packages: {len(packages)} errors={registry.errors}')

# Multiple resolutions exercise pool growth and shared compositor concurrency.
shapes=((96,54),(160,90),(240,135),(320,180))
work=[]
for pidx,pkg in enumerate(packages):
    for shape_idx,(w,h) in enumerate(shapes[:2 if pidx%3 else 4]):
        work.append((pkg,w,h,(pidx*17+shape_idx*7)%97/96.0))
# Repeat enough work to exercise reused buffers and locks without making the release test huge.
work=(work*8)[:860]

def render_one(item):
    pkg,w,h,progress=item
    yy,xx=np.mgrid[0:h,0:w]
    a=np.empty((h,w,4),dtype=np.uint8); b=np.empty_like(a)
    a[...,0]=(xx*255//max(1,w-1)); a[...,1]=(yy*131//max(1,h-1)); a[...,2]=31; a[...,3]=255
    b[...,0]=23; b[...,1]=(yy*255//max(1,h-1)); b[...,2]=(xx*177//max(1,w-1)); b[...,3]=255
    program=pkg.compile(w,h,random_seed=0x324)
    out=renderer.render(program,a.tobytes(),b.tobytes(),float(progress),assets=pkg.load_assets())
    if len(out)!=w*h*4: raise AssertionError(f'{pkg.id}: taille {len(out)}')
    arr=np.frombuffer(out,dtype=np.uint8).reshape(h,w,4)
    if int(arr[...,3].min())<245: raise AssertionError(f'{pkg.id}: alpha')
    return hashlib.sha256(out).hexdigest()

errors=[]; digests=[]
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
    futures=[ex.submit(render_one,item) for item in work]
    for f in futures:
        try: digests.append(f.result(timeout=15))
        except Exception as exc: errors.append(repr(exc))
# Dedicated same-package concurrent burst: shared buffers/GPU lock are stressed simultaneously.
burst_pkg=next(p for p in packages if p.id in {'film_burn','shake_ii','cross_zoom'} )
burst=[(burst_pkg,320,180,(i%13)/12.0) for i in range(86)]
with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
    futures=[ex.submit(render_one,item) for item in burst]
    for f in futures:
        try: f.result(timeout=15)
        except Exception as exc: errors.append(repr(exc))
passed=not errors and len(digests)==len(work)
report={'version':__version__,'status':'PASS_NATIVE_STRESS' if passed else 'FAIL','backend':primitive.capabilities.backend,'abi':primitive.capabilities.abi_version,'renders':len(work),'concurrent_burst':len(burst),'errors':errors[:20]}
text=json.dumps(report,ensure_ascii=False,indent=2); print(text)
if A.report:A.report.write_text(text+'\n',encoding='utf-8')
try: primitive.close()
except Exception: pass
raise SystemExit(0 if passed else 1)
