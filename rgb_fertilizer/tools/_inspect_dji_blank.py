import os, glob
import numpy as np
import rasterio
def inspect(p, label):
    with rasterio.open(p) as src:
        a = src.read(1)
        print('===', label, '===')
        print('path', os.path.abspath(p))
        print('crs', src.crs)
        print('transform', src.transform)
        print('bounds', src.bounds)
        print('shape', a.shape, 'dtype', a.dtype)
        nan_ratio = float(np.isnan(a).mean())
        finite = np.isfinite(a)
        mn = float(np.nanmin(a)) if finite.any() else None
        mx = float(np.nanmax(a)) if finite.any() else None
        print('nan_ratio', nan_ratio)
        print('minmax', mn, mx)
inspect('data/prescription_033013.tif', 'DATA sample')
cands = glob.glob('resources/output/**/fertilizer_rgb.tif', recursive=True)
if not cands:
    print('NO_OUTPUT_FOUND')
else:
    cands.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    inspect(cands[0], 'OUR latest fertilizer_rgb')
