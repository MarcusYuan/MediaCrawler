# 抖音页面采集、有头浏览器与人工接管验收

## 当前状态

离线测试 **117 passed、1 skipped**（另有既有 SQLAlchemy 弃用警告）。源码搜索和 **0.1.5 打包版搜索均通过**。作者接口成功返回真实作品，修复预算预取问题后通过原始响应回放核对并保存。

| 验收项 | 结果 | 验证方式 |
| --- | --- | --- |
| 源码搜索「二十四节气」 | 新增 10 条，10 个唯一 ID，作者字段完整 | 实时 CLI |
| 作者作品 | 原生接口返回 18 条，核对并保存 10 条，全部属于选定作者 | 实时取证＋修复后原始响应回放，未追加平台请求 |
| 打包版搜索「二十四节气」 | 新增 10 条，10 个唯一 ID，作者字段完整，退出码 0 | 从 `/private/tmp` 执行真实二进制，采集约 10.68 秒 |
| 人工验证接管 | 离线通过，实际验证码未触发 | 不主动制造验证码，不声称已完成线上验证码恢复 |

版本：源码与新二进制 `--version` 均为 **0.1.5**。新产物约 159 MiB。原有二进制实测为 **0.1.3**，已备份至 `/private/tmp/mediacrawler-0.1.3-before-browser-fix`。

打包说明：本次是本机 macOS arm64 构建，Nuitka 报告最低系统为 macOS 26.0；脚本中的部署目标 12.0 没有降低实际产物基线，本轮没有扩大为跨平台发布。新缓存首次启动时，macOS 动态库加载校验导致第一个 90 秒版本探测超时；独立启动随后正常输出 0.1.5。调用栈显示时间耗在导入依赖时的 dyld 库映射与校验，不能将该启动延迟解释为抖音采集卡死。

产物：`build/mediacrawler`，166745280 字节（约 159 MiB），SHA-256：`e8b248bc8a60c91dbd6f2613d6421cbad4601d82f85df1bd2de9ed98f8b865a9`。构建报告确认 `media_platform.douyin.browser` 和 `media_platform.douyin.runtime` 均已编入。构建日志与打包版回执位于 `build/verification/browser-0.1.5-*`；最终汇总为 `~/.mediacrawler/runs/dy-browser-acceptance-20261024/acceptance-summary.json`。

用户确认调整验证额度后，真实搜索关键词「二十四节气」保存 **10 条作品**，10 个作品 ID 不重复，全部具备 sec_uid、uid、creator_id、creator_url；creator_url 与 sec_uid 对应。最多允许 2 次搜索请求，每次 count≤10，最终 CLI 回执 ok=true、total_items_added=10。

两个实际标题：

- 一个视频带你看懂【二十四节气】 #科普  #知识分享 #历史知识科普 #抖音知识年终大赏 #二十四节气
- 二十四节气：我 就是中国最独特时间体系！#二十四节气 #夏至 #知识前沿派对 #百young非遗

选取第一条搜索作品的作者，uid=`5816020011`，sec_uid=`MS4wLjABAAAAPcdPhNwg4SDagUqI1PFd5Ne9-nzr9JGHW_EPe3C0I_Y`。用户批准一次原生 count=18 请求后，接口 HTTP 200、status_code=0，返回 **18 条真实作品**，全部归属该作者。

该次实时 CLI 遇到预算保护竞态：页面在首个响应解析期间预取下一页，被拦截的预取请求先报错，使首个有效响应未进入保存流程。修复后新增回归测试，并使用刚才捕获的完整真实响应，经过修正后的采集器、归属检查及实际 JSONL 写入链路保存 **10 条**。10 个 ID 不重复，uid 与 sec_uid 均匹配；回放没有新增平台请求。**作者结果采用“实时接口取证＋修复后原始响应回放”，未额外重复完整的线上 creator CLI。**

作者结果示例：「键盘上的字母为什么这么乱？」「联合国为什么要更换世界地图？」。

初轮搜索因 max_requests=1 仅保存 9 条并返回未完成；作者原生 18 条最初也被单请求 10 条保护发送前拦截。这些保护触发没有被写成成功。用户随后明确同意最多 4 轮验证，以及该次作者原生请求 18 条、最终保存最多 10 条。

## 已查明的请求差异

上游快照为 NanmiCoder/MediaCrawler `8f583999006d5b692272c608440e193ca282e73b`。相对本 fork 已包含的 `8ecfa31`，上游新增 10 个提交，唯一功能修复为 `380b426`（Argus 请求头及回归测试）。本地已有该请求头逻辑，本轮补入上游原版 5 项测试。

本轮记录页面原生搜索的完整 URL、请求头、cookie，与相同活动页面和 cookie 构造出的 CLI 搜索参数进行离线对比。**离线构造的 CLI 对比请求没有发送到抖音。**

| 项目 | 页面原生搜索 | 旧 CLI 搜索 |
| --- | --- | --- |
| a_bogus | 有 | general search 分支主动跳过生成 |
| verifyFp / fp / uifid 参数 | 有 | 搜索参数没有 |
| msToken URL 参数 | 本轮原生请求没有 | 从 localStorage.xmst 构造，本轮为空值 |
| 浏览器和设备参数 | 页面实际环境 | 部分硬编码，与实际不同 |
| 分页与搜索上下文 | 页面生成 search_id、offset、search_source 等 | 自行构造，部分取值不同 |
| 请求头 | 浏览器自行发送 | 自行构造，含 x-tt-argus |

可确认的问题是两条请求链路不一致，且页面原生链路已返回可保存的作品。没有做参数逐一增删实验，因此不能认定 a_bogus 或任意一个参数单独造成此前的 verify_check。

请求证据保存在 `~/.mediacrawler/runs/dy-browser-acceptance-20261024/`。带 `.private.json` 的文件包含完整敏感请求信息，只在本机保存，权限 0600，不能复制到报告、Git 或公共日志。`validated-request-comparison.json` 使用实际 `create_douyin_client` 和 `search_info_by_keyword` 构造方法、原生 cookie 快照进行离线对比，不发送平台请求；只公开字段名称和差异名称。offset/search_id 等分页差异只说明上下文不同，不应解释为首屏失败的直接原因。

## 本轮实现

本轮新增或修改的主要文件：

- `media_platform/douyin/runtime.py`：专用 Chrome 生命周期、实例识别和互斥。
- `media_platform/douyin/browser.py`：页面响应提取、归属检查、去重、人工恢复、预算与预取竞态修复。
- `media_platform/douyin/core.py`：浏览器复用、采集与写入、会话保存、人工接管入口。
- `media_platform/douyin/client.py`：人工验证提示与常驻浏览器流程对齐。
- `main.py`：verify 复用当前窗口、失败时报告部分结果、退出时保留窗口。
- `cmd_arg/arg.py`、`config/dy_config.py`：人工等待与请求预算选项、默认数据目录。
- `tools/box_contract.py`：失败回执支持部分结果，版本升级至 0.1.5。
- `tests/test_douyin_browser.py`、`tests/test_douyin_runtime.py`、`tests/test_douyin_search_errors.py`、`tests/test_douyin_local_fixes.py`、`tests/test_douyin_argus_header.py`：对应离线回归与上游测试。

其他已经存在的未提交文件与修复继续保留；没有把这些已有改动重置或提交。

- 保留既有抖音修复和其他未提交改动。
- 浏览器搜索及作者列表采集为默认方式，旧 API 模式通过 `--dy-request-mode api` 保留。
- 新增 `media_platform/douyin/runtime.py`：以专用 profile 和浏览器 UUID 识别常驻 Chrome；拒绝复用已被其他实例占用的端口；通过操作系统文件锁串行化抖音任务。
- Chrome 使用现有 `~/.mediacrawler/browser_data/cdp_dy_user_data_dir`。正常完成、验证失败及首次中断均保留窗口；后续任务复用同一实例与标签页。
- 页面采集检查作者作品归属，分页去重，严格控制保存条数；手工恢复时保留本次已保存 ID，避免重复保存。
- 修复路由拦截器收尾时的并发处理问题：先完成 abort 再通知消费者，并等待活动路由结束后取消监听。
- 修复预取与请求预算的竞态：额外预取被阻止后仍允许已接收的合法响应完成解析与保存；达到目标条数即可完成，不因无须消费的预取误报失败。
- JSON 模式在采集失败时仍报告本次实际新增输出文件和条数，并显式标记 completed=false。
- 登录和验证要求人工处理。没有自动解验证码或在采集命令里自动发起扫码登录。
- 默认数据目录为 `~/.mediacrawler/data/douyin/`，继续使用既有 JSONL 字段；支持显式指定保存根目录。
- 发布时间筛选暂不支持页面模式：现在明确报错，防止把未经实际筛选的数据当成筛选结果。

## 使用方式

交互采集时加 `--dy-manual-wait`：遇到登录或验证要求会停止采集，在当前终端等待人工输入。完成浏览器中的手工操作后按回车，程序检查本地会话并由用户明确触发恢复；输入 q 停止。本地 cookie 和登录标记检查不等价于平台已经接受后续采集请求。

```bash
.venv/bin/python main.py --platform dy --keywords '二十四节气' \
  --crawler_max_notes_count 10 --get_comment false --get_media false \
  --dy-manual-wait
```

机器模式默认不阻塞等待输入。遇到验证会返回 verify_required（退出码 7），保留 Chrome，并报告已保存数据。可在交互终端运行：

```bash
.venv/bin/python main.py verify --platform dy
```

verify 复用当前页面，不自动刷新或重新搜索；用户按回车后检查并导出 cookie，窗口继续打开。该命令只确认本地登录标记和 cookie，不声称服务器验证已经通过。

诊断保护：

- `--dy-max-requests N`：最多发送 N 次匹配的页面采集请求；0 表示不设置这个额外上限。
- `--dy-max-request-count N`：页面请求的 count 缺失、无效或超过 N 时在发送前拦截；0 表示不设置这个额外上限。
- 保存上限由 `--crawler_max_notes_count` 单独控制。页面请求条数和最终保存条数是不同概念。

## 测试与未完成项

离线回归覆盖页面分页与去重、作者归属错配拒绝、人工接管恢复、恢复后的请求预算、cookie 持久化、专用浏览器重连与互斥、端口实例变化、无效实例记录、部分结果回执、原有 CLI 合同与上游请求头回归。

```bash
MPLCONFIGDIR=/private/tmp/mediacrawler-mpl .venv/bin/python -m pytest -q \
  tests/test_douyin_browser.py tests/test_douyin_runtime.py \
  tests/test_douyin_argus_header.py tests/test_douyin_search_errors.py \
  tests/test_douyin_local_fixes.py tests/test_douyin_session_persistence.py \
  tests/test_douyin_session_readiness.py tests/test_douyin_login_verification.py \
  tests/test_douyin_aweme_detail_params.py tests/test_douyin_no_user_info.py \
  tests/test_cdp_browser.py tests/test_box_contract.py tests/test_cmd_arg_media.py
```

验证边界：真实人机验证本轮未触发，人工恢复已通过离线回归，不能声称真实验证码接管已经完成线上验收。作者修复后未再次执行完整线上 CLI，采用同一真实响应回放验证，不能写成第二次完整在线通过。页面模式暂不支持发布时间筛选，非默认筛选会明确报错。当前不需要用户手动扫码或验证，专用 Chrome 保持打开。

本轮没有修改小红书代码或登录状态，没有删除 profile，没有提交 Git。
