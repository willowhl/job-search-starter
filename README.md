# Job Search Starter

本地求职工具。协助搜索符合条件的岗位。从空白档案开始，收集岗位、核对要求和重复记录，并保存申请结果。可独立运行，也可搭配另行获取的 ApplyPilot skill。

## 三分钟试跑

需要 Python 3.10+ 和 macOS、Linux 或 WSL。以下演示使用虚构岗位，离线运行。

```bash
python3 scripts/initialize.py --demo
python3 scripts/v3_pipeline.py review --run demo
python3 scripts/application_guard.py audit
python3 -m unittest discover -s scripts
```

用浏览器打开本地 `outputs/v3/index.html` 查看结果。正式开始请在另一份全新解压目录运行 `python3 scripts/initialize.py`（省略 `--demo`）。初始化只补缺失的文件。

## 日常工作流

1. 在本地 `private/candidate_profile.json` 填自己的岗位、地点偏好和已确认事实。最低基本薪资可按国家配置，例如 `"US": {"currency": "USD", "period": "year", "minimum_base": 65000}`。空白保持未知。
2. 可把官方岗位链接、招聘编号、JD 核查日期及条件填进 `private/dashboard/job_pool.csv`。如果知道公开 ATS 的指定公司 board token，也可以暂存其职位：

   ```bash
   python3 scripts/v3_pipeline.py fetch --provider greenhouse --board BOARD_TOKEN
   python3 scripts/v3_pipeline.py batch --input private/v3/greenhouse-BOARD_TOKEN-staging.json
   ```

   同样支持 `ashby` 和 `lever`。公开读取只在主动执行 `fetch` 时访问指定 ATS，暂存未审查的职位。批次检查会生成本地视图，可把人工确认过的记录加入岗位表。项目内没有网页搜索引擎。
3. 用岗位表和 `python3 scripts/application_guard.py check --company NAME --title TITLE --url URL --job-id ID` 复核是否已申请。简历放本地 `private/resumes/`。如使用简历匹配，在 `private/resume_registry.json` 的 `resumes` 数组登记 `path`（相对仓库根目录）、`version`、`language`、`routes`、`approved`、`sha256`。批准和散列都应对应你实际审阅的文件。
4. 申请人自行提交后，可在 `private/evidence/` 保存去除登录令牌的官方凭证，再执行 `application_guard.py record-confirmed`。运行 `python3 scripts/application_guard.py --help` 查看参数。成功记录保存在 `application_log.csv`，同时更新岗位表。失败、待确认或交接的申请单独保留状态。
5. 邮件状态可以由本人或在其授权下由助手核对，按同一编号更新本地记录。此发行包自带的脚本不登录邮箱、不填写招聘网站，也不提交申请。

可把这段提示交给求职助手：

> 先读 AGENTS.md 和我的本地档案。按岗位、地点和简历事实做匹配，核对官方链接及招聘编号，把理由、待核实条件和日期记入岗位表。先做线索研究，等我确认后再准备申请。投递完成需要官方凭证。

如适用美国 STEM OPT，可将个人档案中 `screen_stem_opt` 设为 `true`。核对实际雇主的 E‑Verify、I‑983、工时与岗位条款，另外记录 H‑1B / 移民担保。硬性排除需要官方原文与来源。所有身份及表单答案以申请人核实为准。

## 隐私和许可

`private/` 是本地状态，`outputs/` 是生成视图。两处都可能包含真实身份、申请结果和邮件内容。它们已被 Git 忽略，分享时请使用这份初始源码包，避免强制添加本地数据。代码采用 [MIT](LICENSE)。另行取得的第三方 skill 或材料以各自的许可证为准。
