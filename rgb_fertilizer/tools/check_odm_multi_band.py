import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.mask import mask


BASE_DIR = Path(__file__).resolve().parent
TIF_PATH = BASE_DIR / 'resources' / 'input' / '0724RGB_transparent_mosaic_group1.tif'
SHP_PATH = BASE_DIR / 'resources' / 'input' / 'faycn.shp'


def main():
    print('=== 1. 基本信息 ===')
    if not TIF_PATH.exists():
        print(f'[错误] 找不到RGB影像: {TIF_PATH}')
        return
    if not SHP_PATH.exists():
        print(f'[警告] 找不到田块边界 faycn.shp: {SHP_PATH}，后续只做全图检查')
        gdf = None
    else:
        gdf = gpd.read_file(SHP_PATH)

    with rasterio.open(TIF_PATH) as src:
        print('影像路径 :', TIF_PATH)
        print('CRS      :', src.crs)
        print('波段数量 :', src.count)
        print('描述(descriptions):', src.descriptions)
        print('颜色(colorinterp):', [c.name for c in src.colorinterp])

        # 构造一个与代码 detect_band_order 类似的自动识别结果
        desc = [d.lower() if d else '' for d in src.descriptions]
        ci = [c.name.lower() for c in src.colorinterp]
        tags = []
        for i, (d, cname) in enumerate(zip(desc, ci)):
            tag = None
            if 'rededge' in d or d == 're':
                tag = 'RE'
            elif 'nir' in d or (cname == 'gray' and 'nir' in d):
                tag = 'NIR'
            elif 'red' in d or cname == 'red':
                tag = 'R'
            elif 'green' in d or cname == 'green':
                tag = 'G'
            elif 'blue' in d or cname == 'blue':
                tag = 'B'
            if tag:
                tags.append((i + 1, tag, d, cname))
        print('自动识别结果 (band_index, tag, desc, color):')
        for idx, tag, d, cname in tags:
            print(f'  band{idx}: tag={tag}, desc={d}, color={cname}')

        print('\n=== 2. 在田块内部抽样检查各个波段的数值 ===')
        if gdf is not None and not gdf.empty:
            if gdf.crs and src.crs and gdf.crs != src.crs:
                print('[提示] faycn.shp CRS 与 影像 CRS 不同，自动重投影到影像 CRS')
                gdf = gdf.to_crs(src.crs)
            shapes = [geom for geom in gdf.geometry]
            out_image, _ = mask(src, shapes, crop=True)
            data = out_image  # (C,H,W)
            region = '田块内部'
        else:
            print('[提示] 无法使用 faycn.shp，改为在整幅影像中心区域抽样')
            data = src.read()
            h, w = data.shape[1:]
            r0, r1 = h // 2 - h // 10, h // 2 + h // 10
            c0, c1 = w // 2 - w // 10, w // 2 + w // 10
            data = data[:, r0:r1, c0:c1]
            region = '影像中心 20% 区域'

        C, H, W = data.shape
        print(f'[信息] 抽样区域: {region}, shape = (bands={C}, H={H}, W={W})')
        stats = {}
        for b in range(C):
            arr = data[b].astype('float64')
            arr = np.where(np.isfinite(arr), arr, np.nan)
            vmin = float(np.nanmin(arr))
            vmax = float(np.nanmax(arr))
            mean = float(np.nanmean(arr))
            unique_sample = np.unique(arr[np.isfinite(arr)])
            if unique_sample.size > 20:
                unique_sample = unique_sample[:20]
            print(f'band{b+1}: min={vmin:.6f}, max={vmax:.6f}, mean={mean:.6f}, '
                  f'unique_count={int(unique_sample.size)}, sample={unique_sample}')
            stats[f'band{b+1}'] = {
                'min': vmin,
                'max': vmax,
                'mean': mean,
                'unique_sample': unique_sample.tolist(),
            }

        # 简单判断疑似 NIR / rededge 是否退化
        print('\n=== 3. 粗略结论（仅脚本提示，最终以人工判断为准） ===')
        for idx, tag, d, cname in tags:
            s = stats.get(f'band{idx}')
            if not s:
                continue
            vmin, vmax = s['min'], s['max']
            if vmax - vmin < 1e-6:
                print(f'[警告] 可能问题: 标记为 {tag} 的 band{idx} 在抽样区域几乎为常数: min={vmin}, max={vmax}。')
            if vmax == 0 and vmin == 0:
                print(f'[警告] 可能问题: 标记为 {tag} 的 band{idx} 在抽样区域全部为 0，看起来像 nodata 或空区。')

        # 将结果写到一个 json，方便后续留档
        out_json = BASE_DIR / 'check_odm_multi_band_stats.json'
        out_json.write_text(json.dumps({'tif': str(TIF_PATH), 'stats': stats}, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'\n[完成] 已将抽样统计写入 {out_json}')


if __name__ == '__main__':
    main()

