# Mac mini / Mac Studio G4 与七次 Bézier 打印模型

每款机型提供同一外形的两种曲线表示。Mini 的 G4 使用方案 2，保留原直线切点。Studio 的 G4 使用方案 3，重新拟合切点。两种 G4 都由两段过渡曲线在 45° 位置相接。多段七次 Bézier 由 G4 CAD 样条逐跨转换，每个半角 8 段，保留切点、45° 点、半角弧长和曲率。2 mm、3 mm 内轮廓分别采用同样的转换。所有尺寸以毫米计，外轮廓中心为 XY 原点，最低平面为 Z=0。

| 机型 | 外宽 × 外深 | 1 mm 实心薄片 | 全高实心体 | 2 mm、3 mm 壳体的外高 |
|---|---:|---:|---:|---:|
| Mac mini | 127 × 127 | 1 | 50.8 | 50.8 |
| Mac Studio | 197 × 197 | 1 | 100 | 100 |

壳体底部敞开，顶板和侧壁采用同一标称厚度，侧壁沿轮廓法线向内偏移。此版本用于纯轮廓几何，顶面连续平整。

GitHub 保存生成源码、数学说明和两份原始输入：[Mac mini USDZ](data/input/mac-mini-silver.usdz)、[Mac Studio USDZ](data/input/mac-studio.usdz)。模型在本机生成到 `deliverables/`，按 `机型 / 轮廓 / 类别 / 文件` 组织。每个模型提供 `.3dm`、`.stp`、`.sldprt` 各一份。SolidWorks 文件是保存独立实体的原生零件，建模参数通过本项目的轮廓文件调整。

```text
deliverables/
  mac-mini/、mac-studio/
    g4/、bezier7/
      solid-1mm/、solid-full/、shell-2mm/、shell-3mm/
        对应的 .3dm、.stp、.sldprt
docs/profiles/             四份数学说明
data/profile-definitions/   数值控制点、节点、偏移和验收证据
print_models/              生成、导出及验收源码
```

| 数学说明 | G4 | 七次 Bézier |
|---|---|---|
| Mini | [弧长与曲率积分](docs/profiles/mac-mini-g4.md) | [节点插入与七次 Bézier 分段](docs/profiles/mac-mini-bezier7.md) |
| Studio | [重拟切点与过渡曲线](docs/profiles/mac-studio-g4.md) | [节点插入与七次 Bézier 分段](docs/profiles/mac-studio-bezier7.md) |

本版共 **16 个几何模型、48 个本机生成的 CAD 文件和 4 份数学文档**。本地验收记录 `data/delivery-validation.json` 逐件绑定尺寸、原生文件回读证据和 SHA-256。STEP 检查曲线连接、体积、平面和开口。Rhino 和 SolidWorks 保存后分别由各自内核重新打开并检查实体。

按机型下载 CAD，或单独下载数学文档、轮廓数据、验收记录与对比图。 [GitHub Releases](https://github.com/isarmg/mac-mini-studio-house/releases)

## 参考分析

- [《给矩形倒圆角 - (1)》分析笔记](docs/references/zhihu-rounded-rectangle-1.md)讨论直线、三次 Bézier 与圆弧的 G2 接法。
- [《给矩形倒圆角 - (2)》分析笔记](docs/references/zhihu-rounded-rectangle-2.md)说明从弧长曲率构造 G3、G4 过渡的推导及其在本项目的应用。

## 复现

在 Windows 上使用 64 位 Python 3.12、已授权的 Rhino 8 和 SolidWorks。`verify` 仅核查当前交付的文件及既有验收记录，可独立运行。

```powershell
python -m pip install -r requirements.txt
python -B project.py all
python -B project.py verify
```

也可以依次运行 `build`、`rhino`、`solidworks`、`publish`。工作文件位于 `.tmp/printing-build`。两套商业 CAD 默认依次运行，单件完成后关闭文档。旧版侧面接口和底座建模流程可从 Git 历史的 `c4c8eb2` 查看。

## 发布

在 Windows 完成原生回读验收后，提交对应源码，再运行 `python -B -m print_models.release_assets pack`。分发包生成在 `results/release-assets/`。将四个 ZIP 和清单上传到与 `VERSION` 匹配的 GitHub Release 草稿，在 Actions 中运行 **Verify and publish CAD release**，并传入草稿 ID。工作流核对标签提交、ZIP 内容与哈希、CAD 文件验收证据后发布草稿。
