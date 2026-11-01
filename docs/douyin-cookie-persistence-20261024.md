# 抖音登录持久化修复（0.1.2）

## 根因与证据

本轮只做离线分析、合成 Cookie / SQLite / mock CDP 测试和打包；未启动浏览器、未登录、未发起平台请求，未修改小红书实现或登录态，未提交 git。

`/tmp/dy_login3.log` 记录：06:49:50 使用源码 `browser_data/cdp_dy_user_data_dir`，06:50:14 会话就绪，同秒 crawler finished、Browser connection disconnected、Closing browser process、Browser process closed。

代码确认 `DouYinCrawler.start()` 在 `async with async_playwright()` 内运行，但原先正常清理依赖返回后的全局 `async_cleanup()`。退出 Playwright 后才尝试关闭 CDP context/browser，无法可靠要求 Chrome 写盘；launcher 的最后清理实际为进程组 SIGTERM，超时 SIGKILL，不是 Chrome 的正常关闭协议。没有证据证明当次发生 SIGKILL，但可以确认走了进程清理且没有落盘校验或备份。

另一确定问题：原先源码 profile 依赖 cwd、打包版依赖 `~/.mediacrawler`，同名不等于同一个 profile。日志显示一个已有 CDP context，没有证据表明当次用了无痕或连接了别的实例。

## 修改

- 源码与打包版、CDP 与标准持久上下文统一到 `~/.mediacrawler/browser_data/cdp_dy_user_data_dir`。
- 备份文件为同目录 `cdp_dy_user_data_dir.cookies.json`，不会进入仓库。通过 `context.cookies()` 导出，限定 `douyin.com` 及其子域，保留 Playwright Cookie 属性，过滤过期和空值；临时文件 0600、fsync、原子替换。
- 启动后导航前检查浏览器加载的 Cookie；仅缺少 sessionid/sessionid_ss/sid_tt 时用 `add_cookies()` 恢复，不覆盖已存在的有效会话。损坏备份明确报错，不打印 Cookie 值。
- 登录检查通过后立即保存，等待 5 秒，再保存。在 Playwright 仍连接时发送 CDP `Browser.close`（不是仅断开客户端），等待拥有的 Chrome 进程正常退出，再只读轮询 Cookies 数据库。标准持久上下文使用其正常 `close()`。
- 检查 `Default/Cookies` 和 `Default/Network/Cookies`，要求抖音会话名称、有效期和明文或加密值非空；未确认落盘则返回失败，保留 JSON 保险供下次恢复，不谎报持久化成功。
- 自启动 Chrome 若已退出则拒绝连接；抖音持久默认 context 缺失时拒绝创建无痕 context；login 命令 CDP 失败不再静默回退。
- 其他平台保留原有 profile 及清理路径。

旧源码 profile 不做破坏性迁移；旧打包版的默认抖音路径正是新的统一路径。不会移动、删除任何已有 Cookie 数据。

## 离线验证

```sh
.venv/bin/python -m pytest \
  tests/test_douyin_session_persistence.py \
  tests/test_douyin_session_readiness.py \
  tests/test_douyin_login_verification.py \
  tests/test_douyin_search_errors.py tests/test_cdp_browser.py \
  tests/test_box_contract.py tests/test_douyin_aweme_detail_params.py \
  tests/test_douyin_no_user_info.py -q
```

结果：58 passed, 1 skipped。另有一个已有 SQLAlchemy 弃用警告。

测试使用临时 home、合成 Cookie 和 SQLite、mock 浏览器；覆盖权限、过滤、恢复、有效会话不覆盖、损坏与过期备份、加密值数据库判断、退出失败不报成功、正常关闭不用 kill、拒绝无痕回退、保存关闭先于 Playwright 断开。

未进行真实扫码，因此本轮不宣称新的真实会话已落盘；真实登录命令会执行强制数据库校验。备份有效只表示本地 Cookie 存在，不代表平台接受会话。

## 构建与用户操作

版本事实源：`tools.box_contract.APP_VERSION = "0.1.2"`。
构建：`.venv/bin/python scripts/build.py`；产物：`build/mediacrawler`。

推荐重新扫码命令：

```sh
cd ~/workspace/MediaCrawler
./build/mediacrawler --version
./build/mediacrawler login --platform dy --lt qrcode
```

扫码后按页面提示完成验证，不手动关窗口；等程序完成 Cookie 备份、5 秒等待、Chrome 正常退出及数据库校验。任何落盘失败会明确报错，不要把前面的“本地会话已就绪”当作最终持久化完成。

构建实测完成：`build/mediacrawler --version` 输出 `0.1.2`；`build/mediacrawler login --help` 正常退出（0）；`file` 确认 Mach-O arm64。产物约 159 MiB，构建报告确认包含 `media_platform.douyin.session_store`。本机构建日志标注最低 macOS 26.0。首次运行在动态库加载／签名检查处等待较久，随后正常返回版本与帮助。
