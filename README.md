# JSTPrompter-api

智能提词器录像 · JoySun DigiTech 免登录试用版

基于 V0.4.3.10 完整源码整理。浏览器负责摄像头、麦克风、提词显示和编码，服务器负责 FunASR Streaming、行级对齐、提示进度与持久化。录制会把视频分片上传到服务器。本版供短期试用，安装、访问和验收都不要求工作台账号或密码。正式上线前另行启用用户登录及权限管理。

任何知道网址的人都能调用识别服务和上传视频，可能消耗服务器资源。每个浏览器通过本站的随机 Cookie 访问各自的台词、录像和运行记录。有效期为一年，使用同一浏览器配置的人共享素材。清除 Cookie、结束无痕会话、切换浏览器或设备都可能失去访问权，素材仍在服务器上，请及时保存备份。

## M1.2 手机 Web 跟读候选版

启动跟读时按工作台的手机布局决定是否开启本轮优化。旧客户端、桌面布局与缺少原稿映射的请求沿用原有跟读路径。P7 分行文件保持不变。服务端 API 仍为 0.4.3.10，导出 JSON 中的 `display.revision` 为 `M1.2`。

- P0 在局部跟读停住后，用多次新识别结果在原稿中确认唯一位置。回读使用单独的进度版本。尚无证据的文字在 `unconfirmed_spans` 中按原稿 Unicode 字符区间记录，左端包含、右端不包含。保留数字遮罩。
- P1 仅对手机跟读支路的弱语音按包调节增益，上限 3 倍。原录音轨和识别分包长度不变。`speechTransport.audioCapture` 中的 `receivedSamples`、`acceptedSamples`、`emptyFrames` 和 `skippedFrames` 用于区分采集与传输。未收到确认不一定代表服务端丢包。
- P2 仅对完整短语使用定向近音匹配。中英文混读时，后面中文已确认也不会自动补齐未确认的英文品牌。术语表在 `speech/mobile_terms.py`。
- P3 可信短行允许提前追一行。数量、序数和未确认数字继续由原策略处理。跟读回退和前进都逐行滚动。手动选行可直接定位，普通及全屏模式仍保留贴顶两行。

在 `server.latest_speech.inference_events` 中，原跟读器输入见 `follow_input`，手机实际显示进度见 `mobile_follow.progress`，行号见 `presentation.visible_index`，从 0 起算。手机逻辑在 `capture.compactRows` 为真且 `capture.followRevision` 为 12 的会话中使用。查看 `mobile_follow.reason` 可区分连续跟读、回读、术语确认和短行追赶。不要将识别最远位置当作实际阅读位置。

使用 `python3 -B -m unittest discover -s tests` 和 `node tests/web_phone_rows.mjs`、`node tests/web_phone_pcm.mjs`、`node tests/web_numeric_paint.mjs`、`node tests/web_export.mjs` 做本地回归。M1.2 的安装和指定回退命令见同包 README.txt。下方保留历史版本说明。

## M1.1 手机 Web 逐行翻动修正

工作台的台词贴齐提词框上沿，原生和页内全屏贴齐可用屏幕上沿。全屏状态和计时移到底部。开头第 1、2 行同时显示，读到第 2 行只切换高亮，进入第 3 行开始每次只移动一行。正常阅读时，提示线上方为上一行和当前行，下方连续显示后文。手动选行、换稿和回到开头仍可直接定位。

手机端按实际高度保留可见行，滚动时复用相邻节点。跟读确认多行时，显示端逐行推进，不向跟读服务补发定位。匀速播放在每行结束时翻行。电脑显示、P7 分行、P9 识别与变色协议不变。运行记录中的 `display.revision` 为 `M1.1`，可查看 `display.history` 和 `prompt.layout.rowViewport` 核对区域尺寸、行距和提示线位置。行号字段从 0 起算。

运行 `node tests/web_phone_rows.mjs` 验证连续翻行、突发识别结果、暂停、窄屏和切回桌面。以下为上版说明。

## M1 手机 Web 真机测试版

本次固定 P9 文件树 `b884192cae8c2feea22e8067fbc48ee0fe5f34fb`。P5 仍是历史回退版本。M1 沿用 0.4.3.10 API 和 P9 跟读实现，P7 分行、识别、变色、翻行与录制工作流不变。不同屏幕可见行数会有差异。原有重复数字引发的变色停滞仍可能出现。

移动端使用原站根路径，视口宽度不超过 760 CSS 像素，或主指针为触控且宽度不超过 1024 CSS 像素时自动启用。移动端与桌面端共用控件、设备和会话。手机提词框的尺寸及位置单独保存，文字、透明度和播放参数沿用原设置。手机默认优先请求前置镜头，指定设备优先。相机授权、实际可选镜头和编码格式由设备和浏览器决定。

竖屏可直接选择匀速、跟读或手动。横屏时取景区在左，操作区在右。点台词标题可定位、回到首行或编辑，点设置可调整提词和拍摄设备。全屏会保留录制和翻行按钮。若浏览器不支持整个工作台原生全屏，将采用页内铺满，地址栏和系统栏可能保留。全屏预览按所选录制比例显示，比例不同时可留黑边，文字不写入录像。

退出全屏后在右上角导出运行记录。保留原文件名、识别数据与本地诊断，新增 `display.revision=M1`、布局、视口、控件边界、溢出标记及最近 24 次尺寸变化。下载未自动开始时，可在提示中点「点此保存记录」复用同一份文件。导出内容含台词和识别结果，请妥善保管。

## 路由

| 服务 | 入口 |
| --- | --- |
| 智能提词器 | https://jstp.joysundigitech.com/ |
| 提词器兼容入口 | https://jstp.joysundigitech.com/jstp/ 重定向到本站根路径 |
| 数字科技门户 | https://joysundigitech.com/ |
| 产品生命周期数据平台 | https://pldp.joysundigitech.com/ |
| 油茶产业链平台 | https://oicp.joysundigitech.com/oicp/ |
| 电子书 | https://ebook.joysundigitech.com/ebook/ |

工作台左上角品牌按钮打开应用导航，各入口在新标签页打开。提词器全部 API 放在同域的 `/api/`，按独立主机名分流。旧入口、门户页面、其他项目、会话和数据库都保持独立。其他站点可直接引用第一行网址。没有跨站授权、账号同步或小程序代码。

## 部署

面向已运行 Nginx 和 systemd 的 Ubuntu 22.04 / 24.04 或同类 Debian 环境，使用系统 Python 3.10–3.12、CPU 和独立 venv。按以下顺序在服务器上以 root 执行。首次下载依赖与模型需要访问系统软件源、Python 包源、PyTorch CPU 和 ModelScope。建议预留至少 8 GiB 磁盘及数 GiB 可用内存，另计视频容量，实际负载以现场为准。

1. 先为 `jstp` 添加指向现有主机公网 IPv4 的 A 记录。若有 AAAA，须确认本机 IPv6 与防火墙均已正确配置。保留其他域名。外网只需既有 HTTP/HTTPS 入口，内部端口 18765 无需对外开放。
2. 使用干净的 Git 检出。正式发布时在安装前用 `git switch --detach 提交哈希` 固定审核过的版本。以下首装命令不会覆盖已有目录。

```bash
git clone https://github.com/joysun545/JSTPrompter-api.git /root/JSTPrompter-api
cd /root/JSTPrompter-api
bash deploy/dependencies.sh
python3 -B deploy/jstp.py check
```

3. 核对预检中的磁盘、可用内存、DNS、站点文件及原站响应，确认没有正在进行的录制。依赖脚本仅请求补齐缺失的系统包，如 apt 显示待操作列表，请先检查。没有安装或替换 Nginx 的步骤。共享服务器首次部署时，可先执行以下可选命令。

```bash
python3 -B deploy/jstp.py probe
```

它会创建提词器系统用户及发布目录，安装独立依赖并缓存模型。临时进程在一个核心的计算配额内试跑 6 组 600 ms 合成音频，输出进程峰值 RSS 和逐组耗时。设置的内存上限取物理内存的 60% 与当时可用内存减 512 MiB 中较小者，依赖系统 cgroup 支持。该限制针对模型试跑进程，不涵盖依赖安装。命令不会申请证书、改动 Nginx 或开放工作台。结果只反映短时计算负载，不覆盖公网延迟、识别准确率和多人负载。

首次部署与后续更新均运行下列命令。

```bash
cd /root/JSTPrompter-api
python3 -B deploy/jstp.py install
```

4. 无需创建工作台密码。没有专用证书时脚本临时启用本域的 HTTP 验证目录，调用 Certbot webroot 单独申请证书。按现场提示填写邮箱并自行决定是否接受条款。已有同名专用证书时检查有效期与域名。不会申请替换其他站点的证书。
5. 看到 `PASS` 和最终部署版本后再访问工作台。脚本经本机 HTTPS 检查访客模式、首页、健康检查和真实模型加载，以临时访客身份发送 18 个合成音频包，验证 6 个推理窗口、停顿、恢复和尾包，并检查服务实例是否变化。验收会在单独的访客目录内留下合成音频的诊断记录，不访问已有访客的素材。最后显示服务资源统计并对照原站响应。合成音频只能验证推理链路，公网延迟、口播准确率、摄像头和上传带宽仍要从用户设备确认。
6. 浏览器验收只需用新稿试读几句，停顿后接读并录制约 10–15 秒，观察提示线、末字和停止保存，在“我的录像”回放并下载。浏览器要为新域名单独授权麦克风与摄像头。出现保存超时请先按页面提示下载当次录像，避免刷新丢失未保存数据。

如需再次检查，执行下列命令。查看日志时请自行遮盖私密信息，勿外发完整 Nginx 配置、密钥或原始诊断文件。

```bash
cd /root/JSTPrompter-api
python3 -B deploy/jstp.py verify
systemctl status jstp --no-pager
journalctl -u jstp -n 50 --no-pager
systemctl list-timers --all | grep -i certbot
```

如使用 cron 或其他续签机制，请确认其覆盖新证书。续签后仅本域的 Certbot 钩子会为它执行 Nginx 配置检查与平滑重载。可以单独验证续签。

```bash
certbot renew --cert-name jstp.joysundigitech.com --dry-run
```

## P1 运行记录

- 停止跟读时，将原有 JSON 分段写到临时文件，完整写入并关闭后再原子替换。仍在停止时保存，不改变跟读过程中收集的事件和记录格式。
- 仅 `/api/diagnostics/latest` 对支持 gzip 的客户端压缩 1 KiB 及以上的成功响应。浏览器自动解压，下载的仍为 `JoySun_V04310_Workbench_*.json`。服务端保留完整记录，导出仍带最近 200 行和全部推理事件。旧文件无需转换。
- 同一页面导出期间按钮锁定。如果跟读或录像正在收尾，会先等待。服务器同时只处理同一访客的一次导出，重叠请求返回 HTTP 409，页面提示稍后再试。总等待上限 60 秒，超时只中止导出请求，保留本地诊断并允许重试，不会取消保存。
- 部署验收还会使用刚刚收尾的临时访客会话，经 HTTPS 解压并检查记录文件名、样本总数和停止事件。成功时可看到压缩前后字节数。对照旧记录时请在原浏览器刷新页面并导出一次，保留本站 Cookie。

## P2 回读后承接完整的下一行

只在回读重新定位后，原控制器已完成两次恢复确认、已准备下一行但仍缺常规证据时，允许提示线提前承接已读完的一行。原控制器、读取位置和逐字上色分别保持原有结果。

- 适用范围为全文中唯一、未涉及数字和型号保护的 5 至 7 字普通汉字行。重新定位前的最远读取位置必须正好在该行末。前缀和末尾须由同一轮识别中的连续窗口逐字确认，前缀至少有两个窗口提供证据。只允许紧接的一个 600 毫秒窗口补齐，整行匹配后也不能直接跳往再下一行。
- 低音量时仅允许有声前缀之后衰减的一个精确尾字，且原控制器仍处于说话状态。进入暂停、收尾、停止、手动定位、空识别或出现歧义时不能新授权。停顿保持当前行，真正回读仍按原规则重新定位。
- `/api/speech/status` 的 `completeRowHandoffEnabled` 表示开关状态。导出记录的 `server.latest_speech.follow_recovery.complete_row_handoff` 中可查触发次数、最后一次证据和错误。逐次触发可查 `inference_events[].presentation.handoff.kind`，值为 `verified_next_row_v1`。旧记录保持原样。
- 如需只关闭 P2，保留 `/etc/jstp/options.env` 中其他设置，单独加上或修改 `JOYSUN_COMPLETE_ROW=0`，保存录像后在空闲时执行 `systemctl restart jstp` 并刷新页面。删除该项再重启可恢复默认行为。父级展示或恢复交接开关关闭时 P2 也关闭。

## P3 词内“零”的变绿保护

部分口播在“零”前多识别出一个中文数字，规范化时会将两者合成数值。即使后续词语已经读对，旧的数值冲突也可能让变绿一直停在词前。P3 只修正发给浏览器的上色位置。原始识别文本、数字冲突、读取位置、控制器和提示行授权均保留。

- 只接受已确认位置之后独立出现的单个中文数字，前面可以有一个额外的普通汉字。其后至少两个连续有声识别窗口须与原稿逐字一致，覆盖至少四字，包括完整复合词，如“零部件”“零售商店”“零食超市”。前两字也要吻合，组合在全文中须唯一。匹配路径必须只存在这一个数字冲突位置。
- 仅普通跟读、原控制器已信任并提交的新位置可以变绿。首次确认限同一语义行。旧冲突仍在匹配范围内时，每次都复核完整路径。遇到新数字、歧义词、无声识别窗口、暂停保护、恢复确认或结束事件时，P3 不新增上色。已有颜色保持到原进度追上。手动定位或回读重置后，旧位置失效。
- 查看 `/api/speech/status` 中的 `lexicalPaintEnabled`。导出文件中 `server.latest_speech.follow_recovery.lexical_paint` 记录本次定位以来的修正窗口数、最后修正包序号、原位置、新位置和异常类型。逐包查看 `reading_progress` 和 `presentation.cursor`。内部 `presentation_projection.frame` 保留原有判断，便于核对。旧记录不会被改写。
- 仅关闭 P3 时，在 `/etc/jstp/options.env` 中单独设置 `JOYSUN_LEXICAL_PAINT=0`，保留其他设置，保存录像后执行 `systemctl restart jstp` 并刷新页面。删除该项并重启可恢复默认行为。关闭父级展示功能也会关闭 P3。

## P4 分行时保护复合词

在浏览器分词后，只合并两端都是已有合法边界的词片段，例如“零部件”“收货”“发货”。遇到“回收货物”“代收货款”“查验货品”这类交叉组合，优先保留原有边界。已有数字、型号、段落和标点保护优先。缺少分词器时保留原来的保守降级方式。

末两行平衡时，仅当首选字数因词界无法满足，且切点将常见修饰语与新补合的长名词分开、名词后接“的”，才在前行仍有至少四字、两行均符合字数和实测宽度时优先让修饰语随名词移到下一行。屏幕较窄时不强制整组搬动。此偏好不新增不可拆分的长词。原稿与语义对齐输入不变，实际换行位置可能影响提示行切换时间。

P4 的直接回退基线为 P3 `8db4224a2efb958bf897d500786de8e25848743f`。

## P5 暂缓缺少识别证据的单字变绿

有时原稿比语音识别结果多一两个尾字。模糊匹配允许跳过这些字来找回读取位置。如果新增加的一个绿色字完全来自这种跳过，P5 暂时保留上一次显示的颜色。只在普通汉字、末端匹配路径明确且此前字已由当前语音窗口确认时生效。替换错字、数字、型号、受保护的数量和已有的交接授权沿用原有判断。

- 同一轮识别在三秒内补齐缺字，或后续正常进度超过该位置时，显示追上原进度。一个真实的语音端点可补齐有声前缀后的最后一个字。静默、空窗口、停止请求本身没有补色权限。
- 错读、超时或换段后，不能拿孤立末字拼接旧证据。可以重新读出包含该字的唯一原文片段（四至八个字），或继续正常跟读。始终没有足够证据时，最后一个字可能保持未变绿。手动定位及回读重置清空原有等待状态。
- P5 在控制器完成判断后处理发给浏览器的颜色坐标。用 `reading_progress.cursor` 和 `presentation.cursor` 查看实际颜色，用 `reading_cursor` 查看内部进度。导出记录的 `server.latest_speech.follow_recovery.tail_paint` 中，`deferred_count`、`confirmed_count`、`caught_up_count` 分别表示暂缓、补证恢复和正常进度追上的次数。原始录音、识别文本与提示行授权不由此功能修改。
- 请求 `/api/speech/status` 检查 `tailPaintEnabled`。如需只停用 P5，保留 `/etc/jstp/options.env` 的其他设置，将 `JOYSUN_TAIL_PAINT=0` 单独写一行。保存录制后，在空闲时运行 `systemctl restart jstp` 并强制刷新。删除该项并重启可恢复默认行为。停用父级展示功能也会停用 P5。
- 只回到 P4 可检出 `273c8be428a3b61995472c5ba1aaf07f208489ae` 后按下节重新安装。若从 P3 一次升级到 P5，部署脚本的上一次发布就是 P3。

## P6 数字存疑时继续为已确认的后文变绿

当原稿中的一个整数与识别值冲突，逐字变绿可能卡在数值前，提示行却已继续前进。P6 让有充分识别证据的后文恢复变绿，存疑的数字保留原色。它只改变发给页面的颜色信息，保留原始转写、对齐结果、读稿进度、提示行和分行逻辑。

- 原进度因一处数字冲突停住时，须有控制器信任的新进度、连续精确匹配的后文和至少两个有声识别窗口。恢复所用的新证据至少六字，且在全文中唯一。低音量、停顿保护、停止或空窗口本身不授权变绿。若不同的数值使匹配路径从量词重新开始，原进度已前进，前四字和至少五字后文能确认同一个位置时，只让数字保留原色。
- 适用于同一显示行内、后接常用量词的独立阿拉伯整数，最多九位。型号、带符号的数、小数、成组分隔的数、同一待确认区间内的多组数字和缺少识别值的情况沿用原规则。此功能不校对读音或自动修改数字。每轮最多保留 32 处存疑位置，正常进度追上、停止、重绘时仍保留。重新开始、手动定位或回读重置时清空。
- 新页面在启动请求中提供 `capture.numericPaintVersion=1` 和 `alignmentLines`。旧客户端继续沿用原逻辑。`/api/speech/status` 中的 `numericPaintEnabled` 表示服务端开关。导出文件中 `server.latest_speech.follow_recovery.numeric_paint` 的 `applied_count` 是应用修正的窗口数，`unconfirmed_count` 是当前存疑数字的组数，`failure` 记录异常类型。每帧的 `reading_progress.unconfirmed_numbers` 使用从零开始的行号和行内字符范围，按 Unicode 码点计数，包含起点、不含终点。
- 单独关闭 P6 时，在 `/etc/jstp/options.env` 中设置 `JOYSUN_NUMERIC_PAINT=0`，保留其他设置。保存录像后在空闲时执行 `systemctl restart jstp` 并强制刷新。删除该项并重启可恢复默认行为。关闭父级展示功能也会关闭 P6。P5 基线为 `1d753d8918616ff1c6dbebb56647897af10c12fb`。

## P9 跟读细节精修 · 真机候选版

P9 基于 P8。保留 P5 作为已验收的回退基线，保持 P7 分行、原始语音识别结果、匹配器位置和录像流程不变。API 仍为 0.4.3.10。四项改动分别提供开关，使用原工作台协议时默认开启。

| 功能 | 触发条件与边界 | 单独关闭 | 状态字段 |
| --- | --- | --- | --- |
| 逐字变色 | 模糊匹配一次推进多个字，尾部只有一个未获支持的汉字时，先显示到本次实读位置。收到后文再追上，不在空包内补绿 | `JOYSUN_PARTIAL_TAIL=0` | `partialTailEnabled` |
| 术语衔接 | 上一行以已知的“一物一码”类术语结束，下一行的英文缩写分包但已完整确认，并有后续原文证据时，可提前切换一行。缩写不完整、含型号或有歧义时保持原规则 | `JOYSUN_TERM_CUE=0` | `termCueEnabled` |
| 停顿恢复 | 停顿后双字短行一次识别完整，下一行有连续两个发声窗口支持唯一的原文前缀，至少四字且达到半行时，允许恢复跟读。原有双字分包路径保持原门槛 | `JOYSUN_WHOLE_RESUME=0` | `wholeResumeEnabled` |
| 跨句补色 | 已翻入下一行，原句和新句都有明确证据时，处理特定条件句尾“时”漏识别、日历短语开头重复音。仅调整颜色，保留原有数字保护 | `JOYSUN_CONTINUATION=0` | `continuationEnabled` |

在 `/etc/jstp/options.env` 中保留原有设置，按需修改开关并在空闲时执行 `systemctl restart jstp`。在 `/api/speech/status` 核查上表字段。全部关闭可恢复 P8 的跟读行为。逐字变色依赖原有末字保护，术语衔接和停顿恢复依赖原跟读节奏及 P8 恢复开关。跟读日志中的 `tail_paint.partial_count`、`cue_policy.term_cue_count`、`cue_policy.whole_resume_count` 和 `continuation_paint.applied_count` 分别记录触发次数。

语音识别与原稿可能不同，补色只表示当前跟读进度。没有足够原文支持时仍可能暂缓显示。不使用计时器猜读后文。

## P8 跟读与术语保护

P5 仍为已验收的回退基线。P8 从 P7 升级，沿用原有接口版本。分行逻辑和前端文件保持 P7 原样，新增自动测试保护两份稿件中已通过的 8 处断行。屏幕宽度和字号仍会影响最终行数。

| 优化 | 生效条件 | 独立关闭 |
| --- | --- | --- |
| 数字变色 | 独立整数被普通汉字替代，前后文字和多个识别窗口吻合时，存疑数字保留原色，已确认的后文正常变绿。不会把同音字换算成数值 | `JOYSUN_WORD_GUARD=0` |
| 跟读恢复 | 停顿后已读完整的双字行和下一行获得独立确认，或数量误识别后有连续的跨行原文证据时，可提前衔接一行。读成另一个数字时保留原节奏 | `JOYSUN_PAIRED_RESUME=0` |
| 术语补色 | 对既有术语表中的特定误写，若末字出现在行尾且下一行有新语音确认，允许跨过一个空识别窗口补色。空包本身不触发变色 | `JOYSUN_TERM_BOUNDARY=0` |

三项默认开启，分别依赖数字变色、跟读节奏、术语变色，并要求支持原有协议的工作台。可在 `/api/speech/status` 核对 `wordGuardEnabled`、`pairedResumeEnabled` 和 `termBoundaryEnabled`。如需逐项停用，在 `/etc/jstp/options.env` 中修改相应设置并在空闲时重启服务。其他设置保持不变。三项全部关闭后恢复 P7 行为。切换版本或设置前请保存录制内容，切换后重新打开工作台。

## P7 功能与回退基线

**P5 继续作为已验收的回退基线。P6 保留为中间版本，P7 分行规则已通过真机验收。** 沿用 V0.4.3.10 的接口。部署后通过 Git 提交号和下表中的开关核对版本。保存录像后再升级，重新打开页面使前后端同步。

| 项目 | 默认行为 | 单独关闭 |
| --- | --- | --- |
| 数字变色 | 处理数字分包、数前多识别一个字和相邻多组数量。按原稿位置保留存疑数字的原色，有可靠证据的后文继续变绿 | `JOYSUN_NUMERIC_RECOVERY=0` 恢复 P6 数字策略 |
| 跟读节奏 | 误识别后，下一行有连续两次识别支持、独一且完整匹配的 6 至 7 个前缀字符时可追一行。距上次翻行不足 0.9 秒时暂缓未读完行的预测翻行，读完即沿用原逻辑 | `JOYSUN_CUE_RHYTHM=0` |
| 术语变色 | 依据完整术语、左侧已读文字和后续原字识别“一物一码”“质量追溯”“物料清单”等有限同音或近音误写。仅修正颜色，保留原始识别文本 | `JOYSUN_TERM_PAINT=0` |
| 分行 | 在字数和宽度都容许时，调整相邻两行的断点，尽量保留数量短语和复合词。保留手动换行、标点和型号保护 | 工作台根地址加 `?phraseLayout=0` 后重新打开 |

数字扩展沿用 P6 的整数、量词和客户端要求。一次最多核对六组数。新增变绿需要存疑值后至少六个字符及多个发声窗口的证据。若跟读已自行推进，只能保留存疑值原色，此时至少需要五个后续字符。完全漏读、语音证据中断或型号、小数、正负号等情况可能仍按原规则处理。颜色用于辅助跟读，不能代替数字校对。停顿、手动定位或重读后，旧证据不能单独触发翻行。

服务端开关位于 `/etc/jstp/options.env`。保留原有设置，修改后在空闲时执行 `systemctl restart jstp`。访问 `/api/speech/status` 核对 `numericPaintEnabled`、`numericRecoveryEnabled`、`cueRhythmEnabled`、`termPaintEnabled`。启用数字扩展还需开启 P6 的 `JOYSUN_NUMERIC_PAINT`。运行记录的 `follow_recovery.numeric_paint` 和 `follow_recovery.term_paint` 可查触发次数及异常。只需临时关闭全部数字修正时设 `JOYSUN_NUMERIC_PAINT=0`。

**固定退回 P5** 时，完成下节所述备份并确认工作区干净，然后执行以下命令。部署脚本的普通 `rollback` 仅返回上一次安装的版本，可能是 P6。

```bash
cd /root/JSTPrompter-api &&
git fetch origin main &&
git switch --detach 1d753d8918616ff1c6dbebb56647897af10c12fb &&
python3 -B deploy/jstp.py install --reuse-venv
```

## 更新与回退

更新前先保存全部录像，备份 `/var/lib/jstp/data`。备份 SQLite 数据库和媒体时应暂停写入，保留整个目录。获取新提交后检出已审核的版本，再重复安装。发布脚本要求检出目录无未提交文件。依赖按版本单独安装，服务只指向当前版本。

```bash
cd /root/JSTPrompter-api
git fetch origin main
git log -1 --oneline origin/main
```

在该目录执行 `git switch --detach 已审核的提交号` 和 `python3 -B deploy/jstp.py install`。已有同版本的 Python 依赖时可以用 `python3 -B deploy/jstp.py install --reuse-venv`。此选项核对依赖清单和版本后通过链接复用旧虚拟环境，不升级依赖。请保留其所在的旧发布目录。安装阶段失败会尝试撤回本站的配置与版本切换。中断留下 pending 记录时先执行以下回退命令。正常成功部署保留一次回退。

```bash
cd /root/JSTPrompter-api
python3 -B deploy/jstp.py rollback
```

P3 的直接回退基线为 P2 `75370e4b8ff56370bfe8e77808168ff67bb7fe07`。P2 的直接回退基线为已验收的 P1 `dd547d8bda1978c44c7f54c24dc75b4cc9fd2565`。P1 的回退基线是 `3fb2faeae1cb0adfbd9e280db47f341ba921eee7`。部署前用 `readlink -f /opt/jstp/current` 核对当前发布目录。保留该目录和 `readlink -f /opt/jstp/current/venv` 指向的实际环境。自动回退成功后不要再执行一次回退。

首次上线回退会移除新增 Nginx 站点、服务及专用重载钩子，保留工作台数据、系统服务账号、证书和代码目录。DNS 记录仍在，停用期间该域名可能落到原来的默认站点，请按需撤销新增记录。升级回退恢复原来的版本链接、服务文件和本站配置。回退不会改写业务数据，已删除的台词和录像需从备份恢复。

## 边界与维护

- 服务在加载 FunASR 权重时临时启用 PyTorch 2.8 的文件映射，沿用原模型和精度。加载与推理在同一个常驻线程上执行。服务器安装时会用小型权重文件检查映射和数值一致性。若加载失败，请先核对模型缓存是否为新版 PyTorch ZIP 格式，脚本不会自动退回高内存加载。内存映射不能保证在所有主机上都能满足实时推理要求。
- 若跟读中断，导出文件中的 `speechTransport` 包含最近的请求阶段、HTTP 状态、音频序号和服务实例变化。它不记录音频或响应正文。运行记录的其他字段仍可能包含原稿、识别文本和设备信息。可用 `journalctl -u jstp -n 80 --no-pager` 查看是否出现 `oom-kill`。只看重启后的内存读数可能会错过故障前的峰值。

- `/opt/jstp/releases/<commit>` 存放发布版本，`/opt/jstp/current` 指向当前版本。`/var/lib/jstp/data/guests/` 按浏览器分目录，持久保存台词数据库、视频及包含原稿和识别文本的运行记录。旧记录不会自动清空，请管理磁盘并定期备份。新增视频分片写入后须至少保留 1 GiB 可用空间。模型缓存位于 `/var/lib/jstp` 下。没有上传开发机已有的台词、媒体或运行历史。
- 新建 `jstp.service` 使用非 root 用户，只监听 `127.0.0.1:18765`。systemd 将 CPU 配额限制在两个核心的计算量，并设置内存上限为主机的 60%，实际约束依赖服务器的 cgroup 配置。请在低负载时首次部署。不要同时开启多个服务副本，实时语音状态保存在进程中。
- Nginx 关闭本站的 Basic 登录提示，保留 HTTPS、反向代理内部密钥及同源写入校验。只对本站设置请求频率和并发限制。请妥善备份 `/etc/jstp/secret.env`，更换内部密钥会使现有访客 Cookie 失效。不要把 `/etc/jstp`、`nginx -T` 全量输出、开发机数据目录、模型或录制文件加入 Git。
- 发布时只新增标准站点目录中的 `zzzz-jstp.conf`。发现同名站点、冲突路径、端口被占或原站异常时停止。原有站点配置只读，Nginx 重载前执行语法检查。
- 运行时代码保留 FunASR Streaming、V2.1、P2.6、分词分行、暂停和逐行推进、末字上色、恢复后交接及录像保存。部分带较早版本号的模块是当前实现的基类或实际依赖。若只需停用 V0.4.3.10 的恢复后交接，在 `/etc/jstp/options.env` 中单独设置 `JOYSUN_RESUME_HANDOFF=0`，保存后在空闲时执行 `systemctl restart jstp`。撤掉该设置后重启即可恢复。

## 离线测试

Python 需安装 NumPy，前端测试使用 Node.js 22.7+ 或 24。以下测试仅使用临时数据、合成音频和模拟识别结果。Linux 环境中装有 PyTorch 时会额外验证小型权重文件的映射。部署事务测试不需要系统管理权限。

```bash
python3 -B -m unittest discover -s tests
node tests/web_handoff.mjs
node tests/web_workflow.mjs
node tests/web_transport.mjs
node tests/web_export.mjs
node tests/web_word_layout.mjs
node tests/web_numeric_paint.mjs
node tests/web_phrase_layout.mjs
node tests/web_p7_boundaries.mjs
```
