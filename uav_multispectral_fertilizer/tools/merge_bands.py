import rasterio
import os

# 1. 你的输入文件夹绝对路径
input_dir = r"E:\A-PL\Remote image\3.3\smart-rice-src-v1\data\input"
output_dir = r"E:\A-PL\Remote image\3.3\smart-rice-src-v1\data\output"
# 2. 🚨 严格按照多光谱算法期望的波段顺序：[红(R), 绿(G), 蓝(B), 红边(RE), 近红外(NIR)]
# 我已经根据你截图里的文件名帮你填好了（注意红边那个文件名里自带了一个空格）
band_files = [
    "49_transparent_reflectance_red.tif",        # 1. 红
    "49_transparent_reflectance_green.tif",      # 2. 绿
    "49_transparent_reflectance_blue.tif",       # 3. 蓝
    "49_transparent_reflectance_red edge.tif",   # 4. 红边 (带空格)
    "49_transparent_reflectance_nir.tif"         # 5. 近红外
]

# 最终合成好的多光谱图存放路径
output_path = os.path.join(output_dir, "real_multi_band.tif")

print("🚀 开始把单波段缝合成多光谱影像...")

try:
    # 拼装绝对路径
    band_paths = [os.path.join(input_dir, f) for f in band_files]

    # 检查文件是不是都存在
    for p in band_paths:
        if not os.path.exists(p):
            raise FileNotFoundError(f"找不到文件: {p}")

    # 读取第一张图的“骨架”（长宽、坐标系等），作为新图的底板
    with rasterio.open(band_paths[0]) as src0:
        meta = src0.meta

    # 把波段数量更新为 5 层
    meta.update(count=len(band_paths))

    # 像盖楼一样，把每张图一层层写进去
    with rasterio.open(output_path, 'w', **meta) as dst:
        for id, layer_path in enumerate(band_paths, start=1):
            print(f"👉 正在压入第 {id} 层: {os.path.basename(layer_path)}")
            with rasterio.open(layer_path) as src:
                dst.write(src.read(1), id)

    print(f"\n🎉 合成大功告成！")
    print(f"📍 请去这里找你的真·多光谱图: \n{output_path}")

except Exception as e:
    print(f"\n❌ 合成失败: {e}")