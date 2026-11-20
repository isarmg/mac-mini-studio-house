# Mac mini / Mac Studio G4

两款机型分别拟合各自的 USDZ 铝壳侧壁。G4 入口为 `python -m g4`，默认交付目录为 `results/g4`。原仓库的入口、拟合参数和交付目录继续由各自的构建流程管理。

## STEP 文件

| 文件后缀 | 内容 |
| --- | --- |
| `-solid.stp` | 标称尺寸实心体。Mini 为 127 × 127 × 50 mm，Studio 为 197 × 197 × 95 mm |
| `-slab-1mm.stp` | 同一外轮廓的 1 mm 厚实体薄片 |
| `-shell-2mm.stp`、`-shell-3mm.stp` | 底部开放的无孔壳体。顶板和侧壁采用标称 2 mm 或 3 mm 厚度 |
| `-outline-outer.stp` | Z=0 的外轮廓参考面，可以提取平面边界作为草图或 CAM 选链 |
| `-outline-inner-2mm.stp`、`-outline-inner-3mm.stp` | Z=0 的内轮廓参考面 |
| `validation.json` | USDZ 指纹、训练和测试误差、完整样条数据、STEP 回读结果及文件哈希 |

实体和参考面的 XY 原点位于机身中心，底面为 Z=0，单位为毫米。这是原仓库无孔系列对应的 G4 版本。

## 曲线和验收

用截图中的弧长曲率式 `κ(s) = (10u³ − 15u⁴ + 6u⁵)/R`，其中 `u=s/L`。一个角由过渡段、可选的圆弧及镜像过渡段组成。Studio 拟合使中间圆弧退化为一个点，所以两段直接镜像相接。内轮廓先从解析曲线沿法线偏置，再拟合输给 CAD 的样条。

STEP 中的直线和圆弧由 CAD 几何直接表达。积分过渡段采用七次 B 样条，拟合时锁定两端位置及一至四阶坐标导数。对每条过渡段用独立求积和 4097 个参数点比较解析曲线及其内偏移。记录的最大差值按这些采样点计算。

生成后由 Open CASCADE 重新读入每个 STEP。角段和直线的接缝逐处检查位置、切线、`κ`、`dκ/ds`、`d²κ/ds²`。实体还检查有效性、长宽高、开口和顶板位置。G4 检查适用于平面轮廓的连接处。目标 SolidWorks / NX 版本的原生回读另行确认。

## 复现

在本项目根目录用 Python 3.12 运行以下命令。两个 USDZ 路径可按需只提供一个。

```shell
python -m pip install -r g4/requirements.txt
python -m g4 --mini-usdz "/path/mac-mini-silver.usdz" --studio-usdz "/path/mac-studio.usdz"
python -m unittest g4.test_geometry
```

构建先暂存并逐件回读。全部通过后才生成目标目录。再次构建可用 `--output results/g4-next` 指定另一个目录。
