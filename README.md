# InfoStream v1.0 · 个人信息流工作台

这是一个本地单用户原型，用来验证新的信息搜集方式：先保留候选信息，再由用户评分和标记，最后让权重逐步学习。

## 版本与许可

当前首发版本暂定为 **v1.0**。本项目采用 [AI Equilibrium License 1.0 (AEL-1.0)](https://github.com/mofinnear/ai-equilibrium-license) 发布（个人与百亿美元以下企业享 MIT 式自由，百亿级 AI 巨头须遵守开源互惠），需保留版权与许可声明。该许可针对仓库中的项目文件，不授予对 InfoStream 名称/标识、第三方平台内容、帖子图片或用户采集数据的额外权利；信息采集与分发仍须遵守来源许可及相关法律边界。

## 启动

无需安装第三方依赖：

```bash
python3 app.py
```

打开 <http://127.0.0.1:8787>。`--demo` 只会在数据库为空时写入几条演示数据；正式使用时可以不加这个参数。

## 配置与采集

默认配置在 `config/default.json`。本机设置覆盖它并做深度合并，优先级是 `--config` 参数、`INFOSTREAM_CONFIG` 环境变量、`data/config.json`。后两者适合保存自己的过滤规则、来源配额和候选目录；`data/` 不纳入版本库。`config/examples/personal.json` 是当前偏好设置的示例副本。

首次使用时可复制一份本机配置（`-n` 会避免覆盖已有文件）：

```bash
mkdir -p data
cp -n config/examples/personal.json data/config.json
```

随后按需编辑 `paths.candidate_dir` 和 Reddit 的 `connectors.reddit.user_agent.username`；不需要 Reddit 时可以不填。

RSS、Reddit、Hacker News 和 Markdown 候选池统一通过连接器运行：

```bash
python3 -m infostream.collect reddit --dry-run --limit 20
python3 -m infostream.collect rss --dry-run --limit 50
python3 -m infostream.collect hackernews --dry-run --limit 3
python3 -m infostream.collect markdown_pool --input '/path/to/candidates.md' --dry-run
```

`--dry-run` 仍会访问对应来源并把本轮候选保存在 `data/scans/`，但不会导入信息池；正式导入前请先确认来源允许该访问方式，并启动本机 InfoStream。省略 `--dry-run` 后才会导入本机服务。原 `collect_rss_batch.py`、`tools/collect_reddit_batch.py` 和 `tools/collect_hackernews_batch.py` 仍保留为兼容入口。

Reddit 连接器默认不会用占位用户名发起请求。若确认当前访问方式符合 Reddit 条款且已配置合适的 API/访问身份，请在本机配置中填写 `connectors.reddit.user_agent.username`；未配置时连接器会在联网前停止。

`private/connectors/` 中的 X/知乎适配器是本机私有文件，不会进入公开仓库或桌面 App 包；它们只转换用户主动提供的摘录文件，不执行自动翻页或登录态抓取。X 图片页解析默认关闭，只显示原帖访问提示。

运行回归测试：

```bash
python3 -m unittest
```

## macOS 桌面程序

项目提供了一个原生 macOS 外壳。它会自动启动本地 InfoStream 服务，并在独立窗口中打开平台；数据仍保存在当前项目的 `data/infostream-live.db`，不会迁移到云端。

首次生成程序：

```bash
cd desktop
./build-app.sh
open build/InfoStream.app
```

之后可以直接双击 `desktop/build/InfoStream.app`。如果 8787 端口已经有 InfoStream 在运行，程序会复用现有服务；如果没有，则由桌面程序自动启动，退出程序时只关闭它自己启动的服务。

正式数据保存在 `data/infostream-live.db`；如果只想体验界面，可以另起一个数据库运行 `python3 app.py --demo --db data/infostream-demo.db`。
命令行直接运行时，反馈记录和候选目录默认也在项目的 `data/` 下，与本机开发版桌面程序共用；独立分发的桌面程序则把用户数据放在 macOS Application Support，不会把数据库打进 App。

## 已实现

- 候选信息时间线、状态筛选、搜索和来源筛选。
- 一级界面以快速分拣为主；点击标题或“详情”打开本地摘录弹窗，原始网页只在弹窗中主动点击后打开。
- 金融、AI、技术、新鲜事物和新闻条目会在摘录弹窗中生成可缓存的“AI 解读”：分开显示已知事实、可能含义、继续观察和注意事项；当前为本地结构化初读，不替代原文核验。
- “已评分”视图单独列出历史评分条目，评分可以随时重新修改。
- 来源栏按实际平台统一展示，例如 X、知乎、Reddit、Hacker News、FRED；内容主题使用颜值、AI、金融、技术、美学等分类和标签表达。社区采集优先 X、知乎、Reddit，Hacker News 仅作极少量补充；当前建议配额为 X 42%、知乎 34%、Reddit 22%、Hacker News 2%，且 Hacker News 单轮不超过 3 条。
- 评分 0—5 分，以及保留、过滤、观察、合并四种动作。
- 过滤库：过滤只改变状态，不物理删除。
- 图片/截图预览和视觉素材视图，保留原始链接字段。
- 亮色/暗色主题切换，并在浏览器本地记住选择。
- 显示设置：可分别调整正文、标题、菜单栏字号和界面字体，并在浏览器本地记住。
- 候选池导入支持 `图片链接` / `媒体URL` 字段；同一原始链接会自动合并，避免重复刷屏。
- 和谐度标记：敏感内容默认降权；政治和煽动性内容由采集规则在进入主流前排除。
- 可解释的来源、标签、媒体类型权重；每条信息只按最新一次评分/动作计入，改分会替换旧反馈而非继续叠加；过滤动作优先于条目原有评分。
- 扫描策略接口会在搜集前读取当前权重，输出优先来源、主题、降权方向、固定监测项、社区平台优先级和探索配额；负权重只降低优先级，不会自动造成永久过滤。
- 信息瀑布支持 10/20/50/100 条分页，左侧筛选栏和右侧内容流独立滚动。
- 手动添加条目和 JSON 批量导入接口。

关于来源授权、采集方式、摘录/图片、AI 处理和未来云端分发的产品边界，见 [信息采集与分发边界](docs/信息采集与分发边界.md)。该文档是工程/产品备忘，不构成法律意见。

## 导入候选池

向 `/api/import` POST 一个 JSON 数组，或者发送 `{ "items": [...] }`：

```json
[
  {
    "source": "X · AI / 科技",
    "author": "公开账号",
    "title": "一条候选标题",
    "summary": "中性摘要，不先替用户判断价值。",
    "url": "https://x.com/...",
    "published_at": "2026-09-18T08:00:00+02:00",
    "tags": ["AI", "视觉参考"],
    "media": [
      {"type": "image", "url": "https://pbs.twimg.com/...", "alt": "图片说明"}
    ],
    "verification_status": "待核实",
    "tone": "normal"
  }
]
```

例如：

```bash
curl -X POST http://127.0.0.1:8787/api/import \
  -H 'Content-Type: application/json' \
  --data-binary @候选池.json
```

如果已有标准格式的候选池 Markdown，可以用统一连接器导入：

```bash
python3 -m infostream.collect markdown_pool \
  --input '/path/to/每日候选池.md'
```

每次开始新一轮外部信息搜集前，采集器应先读取当前扫描策略：

```bash
python3 scan_policy.py
```

或者读取 `GET /api/scan-policy`。它会把用户评分转换为软性的搜集提示：正向反馈提高相关来源、主题和标签的优先级，负向反馈只减少投入；金融与宏观、新鲜事物雷达仍然固定保留，并为新来源留出探索空间。

登录平台优先使用获准的官方 API/OAuth 或用户主动分享/导入；不得仅因用户已登录就假定脚本化浏览器采集获准。Reddit 等公开页面同样需核对来源条款。图片优先保留原帖链接；未经授权不下载、托管或跨用户分发。

## 后续接入顺序

1. 把 Claude 的 `每日候选池_YYYY-MM-DD.md` 自动转换为导入 JSON。
2. 接入 Reddit 公共社区采集，并按 AI、开源、视觉、独立开发和新产品分组。
3. 先核实 X、知乎、雪球的官方接口和许可范围，再接入获准的数据路径并记录失败/覆盖缺口；未获准的平台保持关闭；Hacker News 每轮限制为少量补充。
4. 增加每日深挖队列、主题监控流和“过滤后重新升温”的回捞。
