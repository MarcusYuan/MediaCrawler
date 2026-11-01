# Douyin login verification fix — 2026-10-24

## Scope and cause

User-authorized minimal fix for `/tmp/dy_login.log`: `_run_login()` called `DouYinClient.pong()` without its required `browser_context`. Merely passing the context there would still access a page after `DouYinCrawler.start()` exited its Playwright lifetime.

## Changes

- `media_platform/douyin/core.py`: for `CRAWLER_TYPE == "login"` only, verify `pong(browser_context=self.browser_context)` while Playwright is live and retain `login_verified`.
- `main.py`: consume that retained result for Douyin; do not call its context-dependent `pong()` after disconnect. Other platforms keep the existing polling path. Douyin machine output records `login_verified` and `verification_method=live_browser_login_markers`, with `api_verified=null`, because localStorage/cookie markers are not remote API acceptance proof.
- `tests/test_douyin_login_verification.py`: true and false outcomes, a required-context pong that must never be called after start(), and no success output for false verification.

No changes to `config/base_config.py` (already dirty before this task), no XHS code/config/login modifications, no login attempt, no commit. Existing `build/mediacrawler` was not rebuilt: it remains 0.1.0 and does not contain this source fix; source CLI reports 0.1.1.

## Verification

` .venv/bin/python -m pytest -q tests/test_douyin_login_verification.py tests/test_douyin_aweme_detail_params.py `: **5 passed**, one pre-existing SQLAlchemy deprecation warning. Final rerun recorded with the research receipt.

Live session check at 05:38 PDT: existing repository Douyin profile, separate CDP port 9233, `DouYinLogin.begin` replaced in that diagnostic process with an immediate `AuthRequired` exception so no login could occur. `DouYinClient.pong()` returned true. This means login markers are present, not that the platform search API works.

Search at 05:39 PDT: source CLI machine mode, separate auto-launched Douyin browser on 9224, no comments/media, max20, concurrency1. Response `data=None`, zero output; CLI incorrectly returned `ok:true`. Research was paused immediately; no subsequent searches/creator requests/downloads. No claim that the account is definitely logged out or needs QR login.

## Binary-first fallback

`build/mediacrawler --version`, `--help`, and `doctor --json` succeeded. Existing build C output shows compiled `CDP_CONNECT_EXISTING=True` and port9222. CLI has no option to isolate that connection. Port9222 is in use by a concurrent task, and attaching could touch XHS; source fallback therefore used existing source config `CDP_CONNECT_EXISTING=False` without editing shared config. No binary crawl was attempted.

Evidence is retained for analysis at `~/.mediacrawler/runs/dy-transcription-20261024/`: session check, batch plan, stdout/stderr, tests and receipt. Raw platform data/media/transcripts are not copied here.

## Remaining limitations

Search API empty response remains unresolved (auth acceptance, platform challenge, API compatibility or other cause unknown); not fixed or retried as part of this minimal login repair. Binary must be rebuilt separately to include the source fix and any future connection-isolation support. No video was obtained, so transcription and per-creator coverage/depth remain HOLD.

## Current verification — 2026-10-24 08:11–08:16 PDT

User confirmed the pong fix and CLI rebuild were already done; this round made no further source changes. `build/mediacrawler --version` is 0.1.2, and compiled `CDP_CONNECT_EXISTING=False` was checked. CLI launched its canonical Douyin profile on owned free port9223, without attaching to the XHS browser. Search `二十四节气 系列` persisted 10 records, demonstrating remote session acceptance at that time. The machine output incorrectly counted zero because writer uses data/douyin while the receipt scans data/dy. Public creator names/sec_uid are not available in its teaching-mode output.

A process-only source fallback was recorded for creator-metadata and paced-pagination capability; no shared implementation/config was edited. Subsequent source search `节气科普` returned empty_data; after about197 seconds pause, small recovery search `每个节气吃什么` returned status_code0/data[] with `search_nil_info.search_nil_type=verify_check`. Online research stopped. This is a platform verification signal, not evidence of zero supply or a reason to bypass access controls; no login command was run. No creators/videos/audio/transcripts were obtained. Current evidence: `~/.mediacrawler/runs/dy-solar-video-20261024T081111/` and `~/.mediacrawler/data/dy/`. Earlier 0.1.0 binary statements above are historical, superseded by this verification.
