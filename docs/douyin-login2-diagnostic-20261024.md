# 抖音 06:03 扫码后验证失败：诊断与修复

## 本轮结论

需要用户重新扫码。没有触发新登录；只请求一次 `二十四节气` 搜索（count=10），没有正式采集、评论、详情或媒体下载，没有操作小红书，没有 git commit。

- `/tmp/dy_login2.log` 指向源码持久 profile `browser_data/cdp_dy_user_data_dir`，CDP 9223，headless=False。
- 启动诊断浏览器前，SQLite 只见加密的 UIFID_TEMP，没有 sessionid / sessionid_ss / sid_tt / LOGIN_STATUS。
- 独立 CDP 9233、同一源码 profile、页面加载并等待5秒后，通过 Playwright 实际读取 cookie：UIFID_TEMP / UIFID 存在，三种会话 cookie / LOGIN_STATUS 仍不存在；HasUserLogin="1"。未输出 cookie 值。
- 唯一搜索响应：HTTP 200，status_code=2483，status_msg="请先登录，再继续搜索吧"。真实结果 **0条**，无示例标题。补齐网关头后仍是2483，不是403，也不是无匹配结果。
- 源码 CLI **0.1.1**；现有单文件 `build/mediacrawler` **0.1.0**。未重新打包：当前属于用户第4分支，平台会话仍不被接受，尚未达到真实搜索成功的打包条件。

## 根因：已证实与未证实

已证实：login.py 的 `check_login_state` 在任意页面 HasUserLogin=1 或 LOGIN_STATUS=1 时就返回成功，不要求会话 cookie。它与本 fork 已收紧的 client.pong 条件不一致。日志06:03:29宣告成功，固定等5秒，06:03:34的core检查发现没有完整会话而失败，随即关闭浏览器。此次观察证明旧 HasUserLogin 标记不代表登录完成，不应放宽 pong 恢复旧误判。

未能追溯证明：06:03扫码时具体有没有出现短信/滑块，以及会话 cookie 当时是从未签发、尚未跳转写入还是随后丢失。没有那个时刻的网络／UI证据，不能断言某一项。现存磁盘和重开浏览器的证据只能确定会话目前确实缺失。旧实现过早宣告成功、仅固定等5秒就结束，确实会使未完成的二次验证／跳转没有继续处理机会；修复覆盖这一缺陷。

## A/B/C逐项核对

### A：上游 client/login/core

来源：https://github.com/NanmiCoder/MediaCrawler/blob/main/media_platform/douyin/client.py

- 多域 cookie 收集：本 fork 的 client.cookie_urls / core.cookie_urls 已列 douyin.com、www、creator、douhot、live；create_douyin_client、pong和update_cookies已调用 convert_browser_context_cookies(urls=...)，工具函数按这些URL调用context.cookies。因此“只取一个域漏sessionid”不适用于当前fork；实际还额外读了全context.cookies，仍没有会话cookie。
- x-tt-argus / uifid：本 fork 原先缺失，移植上游常量与初始化头。保留显式头值；update_cookies额外同步uifid，避免UIFID_TEMP升级为UIFID后头仍旧。此次请求使用这两个头，仍2483；它们不是此次登录缺失根因，补齐的是上游兼容差异，未声称本机复现403。
- 上游 login.py 与本地任务前版本相同；上游 pong 仍接受单独标记。没有全文件覆盖，以免回退本 fork 的业务码上报、禁止自动登录、空结果错误和数量限制。上游detail所需uifid/verifyFp/fp本地已有，保留。

### B：issue #612 / profile

https://github.com/NanmiCoder/MediaCrawler/issues/612#issuecomment-3162163951 的评论建议删除browser_data再试，但另有评论称CDP也有同样问题；它是经验报告，不证明本次profile损坏。当前profile已确认残留旧登录标记而没有会话，故采用保留备份的干净profile重试准备，没有删除任何其他平台目录。

- 诊断前完整备份：`~/.mediacrawler/runs/dy-login2-diagnostic-20261024/profile-before-probe/`
- 诊断后旧profile归档：`~/.mediacrawler/runs/dy-login2-diagnostic-20261024/profile-retired-after-probe/`
- 确认该抖音profile没有运行中的Chrome后移动；源码原路径 `browser_data/cdp_dy_user_data_dir/` 为新建空目录，未启动新登录。
- 打包版 `~/.mediacrawler/browser_data/cdp_dy_user_data_dir/Default/Cookies` 也只做只读会话cookie检查，未见三种cookie；未移动该目录。源码／打包版可写根不同，不应假定源码扫码自动同步到打包profile。

### C：官方FAQ / 人工验证

https://github.com/NanmiCoder/MediaCrawler/blob/main/docs/常见问题.md 说明HEADLESS=False后在浏览器手动验证；原FAQ此段具体以小红书为例，不应声称它直接证明抖音此次发生了滑块。当前HEADLESS和CDP_HEADLESS本来都是False。

修改抖音QR流程：不自动拖滑块；扫码后提示用户手动完成短信／滑块；最多600次、间隔1秒等待本地会话就绪，再等5秒并重新检查后才声明“本地会话就绪，尚未验证平台API”。这不是额外平台API请求。超时抛auth_required，不再sys.exit()默认为成功。main失败文案不再无证据地声称cookie已保存。

## 源码与离线测试

- 新增 login_state.py：统一多域会话cookie＋登录标记检查，忽略非抖音origin和跳转中暂时不可读的localStorage；client.pong与login.check_login_state共用。
- 保留现有CLI错误上报、实时浏览器内验证结果、2483/429等分类，不自动重试平台业务错误。
- 测试覆盖三种session cookie、旧标记无session、延迟写入、多域收集、跳转上下文销毁、非抖音页面、人工验证流程、超时auth_required、网关头初始化及刷新；并跑既有搜索／登录／detail回归。

验证结果：`.venv/bin/python -m pytest -q tests/test_douyin_session_readiness.py tests/test_douyin_login_verification.py tests/test_douyin_search_errors.py tests/test_douyin_aweme_detail_params.py`：**29 passed**，1条既有SQLAlchemy弃用警告；`git diff --check`通过。

## 用户下一步（本轮未执行）

在仓库目录使用修复后的源码，避免旧0.1.0二进制与不同profile：

```bash
cd ~/workspace/MediaCrawler
.venv/bin/python main.py login --platform dy --lt qrcode --headless false
```

1. 在新开的抖音Chrome窗口扫码，并在手机上确认登录。
2. 如有手机绑定、短信或滑块，在**浏览器窗口**手动完成；扫码确认不等于流程结束。
3. 不要关Chrome或只关二维码后就结束；等待网页跳转、终端提示本地会话cookie和登录标记就绪并正常返回。等待上限约10分钟（重检查阶段可能额外等待）；超时则保留错误信息，不要连续硬重试。
4. 本地成功仍非API验证；之后只做小搜索验证，真实结果成功后再按任务要求重新打包。新二进制仍需明确使用其独立profile，不能仅靠源码登录成功推断打包版也登录。

## 证据位置

`~/.mediacrawler/runs/dy-login2-diagnostic-20261024/`：probe.json、probe.log、probe.body、上游client/core/login快照及profile-reset.json。原始响应及profile含分析数据／登录敏感状态，只留本地分析目录，不放入git。单文件CLI --help与--version已核对；旧二进制编译配置可能连接共享9222、且不含最新修复，因此本次隔离诊断使用源码并锁定9233，替换DouYinLogin.begin为禁止调用的保护函数。
