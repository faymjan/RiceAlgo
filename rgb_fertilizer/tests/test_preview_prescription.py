import os, json
from prescription_service import preview_prescription

TEST_TIF = 'resources/input/0724RGB_transparent_mosaic_group1.tif'

def main():
    if not os.path.exists(TEST_TIF):
        print('❌ 测试影像不存在，跳过预览测试')
        return
    info = preview_prescription(TEST_TIF, fertilizer_type='urea', Ns=100, DAT=30)
    # 基本键检查
    required_keys = ['preview','min_n','max_n','fertilizer_min','fertilizer_max','nitrogen_fraction','recommended','recommended_breaks','message']
    missing = [k for k in required_keys if k not in info]
    if missing:
        print('❌ 预览返回缺失键:', missing)
    else:
        print('✅ 预览返回包含所有必需键')
    print(json.dumps(info, ensure_ascii=False)[:500])  # 截断输出

if __name__ == '__main__':
    main()
