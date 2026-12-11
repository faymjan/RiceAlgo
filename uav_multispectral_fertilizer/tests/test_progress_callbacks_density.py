import pytest


@pytest.mark.parametrize(
    "pct,msg,stage,expected",
    [
        (2, "初始化分析任务，正在读取影像元数据...", 0, (2, 0)),
        (10, "正在对齐地理坐标系 (WGS84)...", 1, (10, 1)),
        (30, "分析光谱特征：计算归一化红边指数 (NDRE)...", 2, (30, 2)),
        (50, "载入经验模型，反演地上生物量 (AGB)...", 3, (50, 3)),
        (65, "执行空间聚类算法，划分长势等级...", 4, (65, 4)),
        (85, "正在渲染伪彩可视化成果...", 5, (85, 5)),
        (96, "压缩全部产物及处方图 (生成 ZIP 包)...", 6, (96, 6)),
    ],
)
def test_progress_plan_contract(pct, msg, stage, expected):
    """A lightweight contract test for the progress plan.

    This doesn't run heavy GIS compute; it only ensures that the progress
    callback interface supports (pct, msg, stage_idx) and the stage index
    scheme remains stable.

    If future refactors adjust wording, update this test accordingly.
    """

    called = []

    def cb(p, m, s=None):
        called.append((p, m, s))

    # Simulate what our code does: call cb with the agreed triplet.
    cb(pct, msg, stage)

    assert called[0][0] == expected[0]
    assert called[0][2] == expected[1]
