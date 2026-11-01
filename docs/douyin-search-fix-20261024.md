# 抖音搜索诊断与修复（2026-10-24）

## 结论：需要用户扫码

本轮只做 **1 次**在线搜索请求，关键词 `二十四节气 系列`，请求 count=10，使用独立 CDP 端口 9233 与既有 Douyin 源码 profile。禁止自动登录的诊断保护生效，未扫码、未采集评论、未下载媒体。没有操作小红书浏览器、登录态或采集进程。

响应 HTTP **200**，Content-Type `application/json; charset=utf-8`，body 共 127 字节；业务字段为 `status_code=2483`，`status_msg=请先登录，再继续搜索吧`，没有 data。原始响应及前 650 字节记录在 `~/.mediacrawler/runs/dy-search-fix-20261024/probe1.body` 与 `probe1.response.json`。

诊断时 HasUserLogin 本地标记仍为真，但 cookie 中未见 sessionid、sessionid_ss、sid_tt 或 LOGIN_STATUS；UIFID、UIFID_TEMP、s_v_web_id 存在。平台明确拒绝未登录搜索：不是“搜索无匹配结果”。本地标记是过期／不完整会话的误导信号，不能当作 API 登录有效证明。

另一根因是程序吞错：core.search 对 data=None/[] 直接 break，对 DataFetchError 也只记日志后 break；main 见 start() 正常返回便输出 ok:true。

## 上游对照

对照当日 NanmiCoder/MediaCrawler main 的 `media_platform/douyin/client.py` 与 `core.py`。本地搜索路径 `/aweme/v1/web/general/search/single/`、参数及对 general search 不生成 a_bogus 的逻辑与上游一致。client 的既有差异是上游增加网关请求头。此轮并没有 HTTP 403、ArgusSecurityPlugin 错误或签名错误证据，没有添加固定网关头，也没有尝试绕过访问控制。登录恢复后是否还有第二层兼容问题尚未验证。

上游快照保存在上述 runs 目录的 upstream-client.py / upstream-core.py；来源：

- https://github.com/NanmiCoder/MediaCrawler/blob/main/media_platform/douyin/client.py
- https://github.com/NanmiCoder/MediaCrawler/blob/main/media_platform/douyin/core.py

## 源码修复

- client.request：检查 HTTP 状态、JSON 类型及业务 status_code；2483 分类为 auth_required，保留 HTTP 状态、平台码和原因；429 分类为 rate_limited；异常响应立即抛错，不重试。
- client.pong：本地登录标记必须同时有会话 cookie，避免旧 HasUserLogin 导致显式 login 跳过二维码。仍只声明本地检查，不声明 API 已验证。
- client.search_info_by_keyword：请求 count 限制在 1–10；校验 data 必须为列表。
- core.search：不再吞掉异常；首个请求空列表、缺失／null data、无可用新作品均失败；修复小于 10 条被强行扩大、API 固定取 15 条、结果超出上限的问题；处理空合集卡片，遵守 has_more，无新作品停止。
- core.start：采集任务若本地会话检查失败，直接要求扫码，不自动进入登录流程；显式 login 命令保留交互登录。
- main._run_crawl_json：将抖音 DataFetchError 转为 ok:false，保留明确错误码；auth_required 退出码 4。
- 保留任务开始前已有的 pong 调用修复、配置等未提交修改；没有修改共享配置文件，没有 git commit。

## 验证与版本

离线回归：`tests/test_douyin_search_errors.py`、`tests/test_douyin_login_verification.py`、`tests/test_douyin_aweme_detail_params.py` 共 **19 passed**，一条既有 SQLAlchemy 弃用警告。覆盖 2483/HTTP 403/429、空及 blocked/非对象 JSON、空结果、异常卡片、小请求上限、CLI 失败 envelope/退出码与过期标记。git diff --check 通过。

真实结果 **0 条**，无示例标题。发现明确要求登录后立即停止在线验证，没有第二次请求、正式采集或视频下载。不能宣称搜索已恢复可用。

**未重新打包**：用户要求修复可用后再打包，而真实搜索尚待扫码验证。现有 build/mediacrawler 实测 **0.1.0**（不含本轮修复），源码 --version 为 **0.1.1**；本轮未改版本号。旧二进制编译连接配置可能连接共享 9222，因此本轮诊断依规则使用可隔离源码，不使用它采集或登录。

## 用户登录入口

在 `/Users/yuanpeng/workspace/MediaCrawler` 执行：

```bash
.venv/bin/python main.py login --platform dy --lt qrcode
```

二维码出现在自动打开的 **Douyin Chrome 窗口登录弹层**；代码还调用 PIL Image.show()，可能额外打开系统图片预览窗口。不是终端字符二维码，也没有固定二维码文件路径。登录态写入源码目录 `browser_data/cdp_dy_user_data_dir/`。本轮没有执行该登录命令；扫码和任何浏览器验证均由用户完成。

扫码后再按用户规定做最多 2 次小请求（每次不超过 10 条，间隔 1–3 分钟），无评论／媒体；确认真实结果后才重新打包并核对版本。本报告不把本地登录成功当成该验证完成。
