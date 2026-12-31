# WMCL

第三方 Minecraft: Java Edition 启动器（命令行 + 自绘 TUI）。**独立项目**，与 Mojang Studios、
Microsoft 没有任何隶属、赞助或背书关系。

> WMCL is an independent, third-party launcher. It is not affiliated with, endorsed by, or
> associated with Mojang Studios, Microsoft Corporation, or any of their subsidiaries.
> “Minecraft” is a trademark of Mojang Synergies AB.

Contact: **gzmn@vip.qq.com**

只做三件事，边界写清楚：

- **只启动用户本人拥有的游戏。** 登录只走 Microsoft 官方账号（OAuth 设备码 → Xbox Live → XSTS →
  Minecraft Services）。没有离线/本地用户名启动路径，不使用第三方认证服务（authlib-injector、
  外置登录、皮肤站），也不使用别人的 client_id。没有通过所有权验证，就没有任何能走到启动的代码路径。
- **不打包、不分发 Minecraft 本体。** 只按用户的账号下载官方发布的版本文件（走 BMCLAPI 镜像加速），
  jar / assets / libraries 全部落在用户自己的目录里。
- **皮肤只读官方档案。** 头像取 `sessionserver.mojang.com` 里登录账号自己的 textures，不支持第三方
  皮肤站，不提供任何自制披风。

一个把「HMCL 式下载能力」做进自己代码里的启动器内核 + 自绘 TUI。
目标环境：Arch/CachyOS + niri（`xwayland: false`）+ 老 Intel 核显（HD4600）。

- **不做任何图形依赖**：CLI 纯终端，TUI 自己拼 ANSI 转义序列（连 curses 都不用）。
  v1.16 起移除了 PyQt6 GUI，只保留 TUI。
- **网络只有 BMCLAPI**：版本元数据、客户端 jar、libraries、资源对象、Fabric、NeoForge 全部来自 `bmclapi2.bangbang93.com`。
- **彻底绕开 `installer.json` 那个坑**：NeoForge 安装器 jar 从 BMCLAPI 的 maven 下载，`install_profile.json` 直接从 jar 内解包，processor 本地跑。

> v1.2 起曾用名 `mcl`；v1.3 正式更名为 **Wow! Minecraft Launcher (WMCL)**，命令、包名、数据目录同步改成 `wmcl`。

---

## v1.24.23 改了什么（选中行反白配色纳入主题角色，可被主题文件覆盖）

选中行高亮（反白）原来在 `ansi` 里写死前景亮白、背景灰 `(90,90,90)`，主题换色时它不跟着
变。现在拆成两个主题角色，跟 title/ok/warn 那组一样走 `set_palette()`：

- `sel_fg`：选中行前景，默认 `(215,215,215)`
- `sel_bg`：选中行背景，默认 `(90,90,90)`

主题 JSON 里可直接写这两个角色；`highlight` / `selection` / `selected` / `on_selection`
等别名会分别折到 `sel_bg` / `sel_fg`。noctalia 模板 `contrib/noctalia/wmcl-palette.json`
也补了这两行（前景取 on_surface、背景取 outline）。内置默认观感不变；主题热重载（`e`）后
选中行配色跟着一起换。

## v1.24.22 改了什么（包内不再带 pyc，减包体）

发行包不再打进 `__pycache__` / `*.pyc`：之前打包前 `compileall` 生成的 25 个字节码
占了大头，去掉后包体明显变小。字节码本来就跟 Python magic version 绑定，跨版本对不上
照样要重编，带在包里收益有限。

- `bin/wmcl` 本来就有兜底：发行包缺 `__pycache__` 时，在子 shell 后台跑一次
  `compileall`（脱离进程，`exec` 不等它）；首跑现场编译约 190 ms，第二次起命中 pyc。
- 安装目录只读时编译写不进去会静默降级，每次解释 `.py`，功能不受影响，只是首跑慢一点。
- 打包配方改为排除 `__pycache__/` 与 `*.pyc`，不再预先 `compileall`。

## v1.24.21 改了什么（全屏模组/日志页顶栏时钟不再被 clear 抹掉）

全屏模组页、日志页整屏重绘时先 `scr.clear()` 清屏，而这两个视图没有像主界面那样
把右上角的版本号 + 时钟写回第 0 行。按键上下切换触发整屏重绘后，时钟会被抹掉，
要等下一个空闲 tick（最多 1 秒）才由 `_draw_clock()` 补回来。现在 `draw()` 在
log / mods 两个全屏分支画完后都补调一次 `_draw_clock()`，重绘帧本身就带时钟；
`test_tui.py` 新增模组页顶栏时钟还在的断言。

## v1.24.20 改了什么（选中行 btop 灰条；账号信息居中；搜索框光标；尾部列不被裁）

四处 TUI 打磨：

- **选中行换成 btop 式灰条，不再用 REVERSE 翻转**。新增 `SELECT` 样式角色：
  truecolor 下前景亮白、背景中性灰 `(90,90,90)` 叠加粗体；256 色降级到灰阶 240；
  16 色退化为白字亮黑底。实例列表、模组列表、选择弹窗（pick）三处统一套用；
  确认框按钮、激活账号、新刷日志行仍保留原来的反色语义。
- **账号信息跟着头像水平居中**。左栏用户名、状态徽章、账号数三行在框内居中，
  和上方居中的头像同一中心线；`_Rows.line` 新增 `align="center"`。
- **版本/模组选择弹窗的搜索框光标钉到正确位置**。空过滤时占位灰字只是提示，
  真光标回到输入行最左（原先误钉在占位文本末尾）；有输入时跟到文字末尾。
- **右侧状态/大小、版本号列优先保留**。名字超长时先裁名字，不再把右边的
  `on/off + 大小`、`→ 版本号` 挤出框；模组全屏页和中栏实例列表都按这个顺序排版。

`test_selection_style.py` 改为断言选中行等于 `ansi.SELECT` 灰条样式。

## v1.24.19 改了什么（选中行粗体 + 反白叠加）

v1.24.18 把三处方向键选中列表的 `REVERSE`（反白）换成了纯 `BOLD`，反白高亮丢了。
本版改回叠加：选中行样式 = `BOLD | REVERSE`，输出 `\x1b[1;7m`，粗体和反白同时保留。
覆盖实例列表、模组列表、选择弹窗（pick）三处；`test_selection_style.py` 断言同步改为
两个位都置位。

## v1.24.18 改了什么（头像居中；标题两侧空格；选中行粗体）

三处外观微调：

- **头像在左栏内水平居中**。原来 8 列头像贴左对齐，现在按 `(栏内宽 − 8) // 2` 算偏移，
  窄栏（栏内不足 8 列）时退回贴左。sixel 定位坐标跟着走，测试里的头像格断言改成居中后的列号。
- **框标题两侧都留一格空格**。`_box` 原来只有右侧一个空格（`Users ──`），左侧紧贴 `╭`；
  改成 ` {title} `，和浮窗框（`_modal_frame`）、框内小节标题（`_section`）对齐。
- **方向键选中的列表项改用粗体**，不再反色。实例列表、模组列表、选择弹窗（pick）三处
  `REVERSE` 换成 `BOLD`（此改动在 v1.24.19 改回叠加 `BOLD | REVERSE`）。保留反色的只有两类语义不同的高亮：确认框的 `[Y] es` 按钮，
  以及账号列表里的「当前激活」账号；日志页新刷出的行（`fresh`）也仍是反色标记。

新增 `tests/test_selection_style.py`：构造 TUI 渲染主界面，找到带 `▸` 的选中行，断言它的
style 位含 `BOLD`、不含 `REVERSE`。

## v1.24.17 改了什么（空闲只画顶栏；整段输出扩到全角）

两件事，一件主循环，一件 flush。

### 空闲的每秒不再整屏重画

原来主循环的条件里带一个 `now - last >= 1.0`：什么都不按，也每秒 `draw()` 一遍。整屏
一次 2.4 ms，在 i5-4330M 上要 5–6 ms，而那一秒里真正变的东西只有一个——顶栏右侧的
`%H:%M:%S`。现在拆成两条路：

- 有东西真变了（按键、`scr.dirty`、窗口尺寸、登录弹窗、游戏在跑）才整屏 `draw()`；
- 都没有、只是秒数跳了，就只重画顶栏那一段时钟（`_draw_clock()`，~0.25 ms，实测整屏
  1 段 CUP + 十几个字节）；
- 另加一条 `now - last >= 5.0` 的兜底：万一外部程序把屏写花了（日志没走 alt screen、
  有人 `cat` 了个文件），最多 5 秒自愈一次。

副作用比省 CPU 更值钱：**sixel 那层头像像素不再每秒重发**。上一版头像行每秒被整屏重画
标记成 `repainted`，`_sixel_after` 就每秒重发一遍 DCS（64×64 约 6–10 KB 转义序列），
foot 里表现为头像轻微闪一下。现在空闲期一次都不发。

实测（这台云主机，pty 真终端，空闲 20 秒）：

| | 空闲 20 s 的 CPU | 每秒 sixel DCS |
|---|---|---|
| v1.24.16 | 24 ms（0.12%） | 1 次 |
| v1.24.17 | **11 ms（0.06%）** | **0 次** |

### flush 的「连续段一次定位」从 ASCII 扩到全角

v1.22.1 只把连续的 ASCII 合成一段（`[r;cH` + 一整串），理由是 ASCII 每字都 1 列、
任何终端都一样。全角字符当时还是逐字绝对定位，怕的是「宽度表与终端对不上就把后面顶
出去」。现在放开，但要先过一道校验：

- 段内按 `char_width()` 累加宽度，跟「段跨越的列数」比；
- 相等才整段输出（`_normalize_row` 已经保证双宽字的右半格是 `None`，所以按宽度推进
  与终端自己的排版必然一致）；
- 不等就退回逐字绝对定位——emoji 变体选择符、ZWJ 序列这类表里对不上的字，宁可多写
  几个 CUP，也不让整行被顶掉。

顺带把「行尾一整段默认样式空格」改成 `EL`（`[K`）擦到行尾，不真写几十个空格。

整屏 100×40 实测：**13247 → 10539 字节（-20%）**，纯 Python 侧耗时 1.82 → 2.01 ms
（多出来的是宽度累加，可以忽略；而终端少解析 2.7 KB 转义序列，在 foot 里是净赚）。

测试跟着补：`test_ansi.py` 断言「纯 ASCII / 纯 CJK / 中英混排各 1 次定位、两种风格 2 次、
合并后渲染不错位」（`gridlib` 补了 `EL` 的支持）；`test_sixel.py` 加三段 pty 断言——
空闲 2.6 秒只出现第 1 行的 CUP、没有 `2J`、没有 DCS。

## v1.24.16 改了什么（首帧少付 37 ms：把 import 拆懒）

`wmcl` 敲下去到第一帧出来，原来要 187 ms（这台云主机实测，i5-4330M 上按比例更久），
其中 47 ms 花在 import 上——而且有一大半是首帧根本用不到的东西：

- `wmcl/__init__.py` 里三行即时 re-export（`Meta` / `Downloader` / `config` 的那几个名字）
  让**任何** `import wmcl.xxx` 都先把 meta + net 拖进来。改成 PEP 562 的模块 `__getattr__`：
  `from wmcl import Meta` 照样能用，但只有真伸手拿的那一刻才导入。`import wmcl.ansi`
  从 30.8 ms 掉到 **8.7 ms**。
- `cli.py` 顶部的 `install` / `loaders` / `launch` / `java` / `meta` / `net` / `doctor` /
  `auth` 全部下沉到各自的 `cmd_*` 里就地 import。裸 `wmcl`（进 TUI）只付 argparse + config
  的钱：`import wmcl.cli` 从 46.6 ms 掉到 **14 ms**。
- `tui.py` 里 `Meta(Downloader())`、`run_doctor` 就地 import；`auth` / `java` 用了个
  20 行的 `_LazyModule` 代理（`auth.xxx` 第一次被访问才导入，20 多处调用点一行都不用改）。
  `skin.py` 的 `urllib.request` 挪进 `_get()`——离线账号画棋盘格根本不用联网。
- 三个数字：首字节 130 → **99 ms**，首帧 187 → **150 ms**，RSS 不变（14 MB）。

打包配方当时把 `__pycache__` 一起打进 zip（`python3 -m compileall -q wmcl`，532 KB）；
**v1.24.22 起包内不再带 pyc**（见上），首跑由 `bin/wmcl` 后台兜底编译，第二次起命中 pyc。
pyc 的 magic 跟运行时 Python 版本对不上时 CPython 自己会重编，不会错。

## v1.24.0 改了什么（快捷键提示走 btop 那一套）

底栏原来是一排同色的键名 + 灰字说明，扫一眼分不出哪个是键、哪个是说明。现在按 btop 顶栏
的写法：

- **键名带下划线，相邻键名换色**。四色一轮（`TITLE → OK → WARN → LABEL`），`↑↓ select`
  是青的、`⏎ launch` 是绿的、`q quit` 是黄的……说明文字保持灰字；主题热重载（`e`）之后
  颜色跟着变，不用重启。
- **框标题也带下划线**，和键名同一套强调方式：`Users` / `Instances` / `Instance` /
  `Globals` / `Mods` / `Game log`，浮窗（命名框、确认框）的标题同样。
- **hint 的宽度改按显示列算**（`dwidth` 而不是 `len`），`↑↓`、`⏎` 这类符号之前会把
  后面说明的列位置算错一格，窄屏上最后一项经常被多砍掉。

踩到一个必须记下来的坑：真彩色的 style **不是**「属性位 + 颜色值」，而是 `rgb()` 查表拿到
的一条现成 escape 串（`_RGB_CODE[idx]`）。所以 `TITLE | UNDERLINE` 什么都不会发生——返回
的整数还指向那条没有 `4` 的串。为此在 `ansi` 里加了 `add_attr(style, bits)`：拿 idx 回表
找到 `(fg, bg, attr)`，带上新的属性位重新生成。16 / 256 色那一支（`fg(n)` 打包）没有表，
直接按位或即可，函数里分开处理。

新增 `tests/test_hints.py`：单元断言 `add_attr` 后 escape 里真有 `4` 属性且颜色值不变、
16 色分支走位或；pty 抓原始流，断言带下划线的 SGR 里至少出现 3 种不同前景色（四色环），
并确认底栏文案一个没丢。

## v1.23.3 改了什么（断点判断从「一刀切」变成三条规矩）

上一版是「先撞到边界，再往回想 12 列有没有空格」。实测这个判断本身还带着三处毛病：

1. **干净的断点也被回退**。断点正好落在空格上（`… Sections UBO,␠|capacity`），本来断得
   干干净净，回退逻辑却继续往回找空格，把 `UBO,` 挪到下一行，下一段反而更短、更零碎。
   现在先看两个条件：本段结尾不是空格、断点那个字符也不是空格，才认为「真断在词中间」。
2. **回退窗口写死 12 列**。MC 日志里的长标识符（`net.neoforged.fml.loading.…`、NBT 路径、
   URL）动辄 20+ 列，12 列窗口够不着，照样劈开。改成 `max(12, width // 4)`：95 列时给到
   23 列，60 列时给到 15 列，宽度越窄窗口越小（窄窗本来就没有回退余地）。
3. **断点会落在 `[logger]` 里**。60 列窗口下 `[minecraft/DynamicUniformStor` / `age]: …`
   这种断法，下一行看着像另一条记录。现在断完检查方括号配平，不配平就退到最后一个 `[`
   之前，让 `[minecraft/DynamicUniformStorage]:` 整段独占一行。

顺带两个跟折行绑在一起的东西：

- **tab 按「段内列」重新展开**。之前用整行的原文列算 tab stop，续行的第一个 `\t` 会错位
  1–7 列；现在每段从自己的第 0 列算，和终端渲染一致。
- **颜色按段判断**。`_log_sty` 从「每行一个颜色」变成「每行一个颜色列表」，一条 INFO 行里
  恰好出现 `Exception` 字样时，只有那一段变红，不会整条记录都红。

性能实测：一条 190 字符的 NeoForge 日志在 95 列下折行约 61µs、60 列约 71µs；一屏 27 条
首帧 ~1.7ms，之后全命中缓存（窗口宽度变了才重折）。

## v1.23.2 改了什么（折行终于不再「显示不全」）

上一版只是按显示宽度硬折，实测还有三处会让折过的行看着仍被截掉：

1. **日志里带 `\t`**。`char_width("\t")` 算 1 列，终端却跳到下一个 tab stop（8 列），
   于是这一行后面整体右移 7 列，末尾那截跑到框外——写进绝对定位的帧里更糟，tab 会真的
   推动光标把整行顶歪。现在 `_log_cell()` 先把 `\t` 展开成到下一个 8 列表位的空格，
   再算宽度；`\x00`–`\x1f`（`\x08` 退格、`\x07` 响铃）一律丢掉，OSC（`\x1b]0;…`）
   整段剥掉——它们残留下来的正文会冒充日志文字。右栏日志尾巴和 `c` 的 crash 全文同样处理。
2. **断点劈在单词中间**。`overl` / `oaded?` 这种断法读起来就像少了半句。现在断点先落在
   边缘，再往回找最近的空格（最多退 12 列）才切，`UBO,` / `capacity limit…` 各归各段；
   400 字符无空格的长串（base64、URL）仍然硬断，因为没有更好的断点。
3. **正文少占一列**。`iw` 从 `w - 4` 收到 `w - 3`，吃满框内宽度（x=2 起，到右竖线前一列）。

另外 `put_line` 上挂了最后一道 `clip(s, iw)`：折行再出错也不许盖掉右边框。新增
`tests/test_wrap.py` 守住这些：ASCII / CJK / 带 tab / 带控制字节 / 400 字符无空格串在
95 列下每段宽 ≤ 95，12 列、3 列窄窗也不越界；pty 里 100 列和 60 列各跑一遍，断言
**每一行的右竖线都在第 98 / 58 列**——内容写宽了会先占掉它，这是最硬的判据。

## v1.23.1 改了什么（y/n 询问改成浮窗，不再读秒）

底栏那一行 ` Delete "x"? … [y/N] ` 加 3 秒超时的做法有两个毛病：提示和底栏快捷键挤在
同一行，看不出是在提问；而超时等于替人回答「否」——偏偏最需要人拍板的那一问（令牌过期
要不要现在重登）被猜掉了。

现在的 `confirm()` 是一个真浮窗，跟命名框、选择框同一套骨架：

- 圆角边框，标题 `Confirm`，问句作为正文按显示宽度折行，能显示多行；
- 底边中间嵌 `y yes  n no`，不再出现 `[y/N]`；
- `y` / `Y` / `⏎` 是「是」，`n` / `N` / `Esc` / `Ctrl-C` 是「否」，其它键当没按；
- **没有超时**：不按就一直挂着，顶栏时钟照走（每 0.5s 重画一次时钟，不重画整屏）；
- 浮窗居中、只重画自己那块，背后主界面不重绘（窗口尺寸变了才铺一次）。

调用方一行都没改 —— `act_delete`、`act_clone`、`relogin` 还是
`if not self.confirm(...): return self.toast(...)`，行为只是从「底栏单键」变成「浮窗」。
新增 `tests/test_dialog.py`：浮窗居中不压底栏、等 3.4 秒仍挂着、按 `x` 不动它、
`n`/`Esc` 取消、`y`/`⏎` 确认。

## v1.23.0 改了什么（`g` 看选中实例的日志，最后启动挪到右栏）

### `g` 不再只认「正在跑的那个」

以前 `g` 只有一个来源：`self.game`（logpipe 里的那个进程）。没启动过就只弹一句
`No game log yet`，选中的实例和日志也对不上。现在是「选中实例的日志」：

- 选中的实例**正在跑** → 用 `GameLog` 管道，实时、可翻、框角显示 `run 0:12` / `exit 0`；
- 选中的实例**没在跑** → 读它自己的 `logs/latest.log`（新模块 `wmcl/tailfile.py`），
  框角显示 `log 2s`（文件多久前被写过）+ `行号/总行数`；
- 没有 `logs/latest.log` → `No log for <name>: launch it once first`；文件是空的 →
  `Log for <name> is empty`。

`TailLog` 和 `GameLog` 是同一套接口（`count/line/base/rev/label/alive`），所以日志页的
折行缓存、跟尾、逐段滚动一行代码都没改：

- 只读最后 1 MiB、保留 4000 行 —— 崩了要看的就是尾巴；
- 剥 ANSI、`\r`/`\n` 等价断行、首行被截半时丢掉；
- 按 `(mtime, size)` 判断是否重读，`_draw_log` 每帧 `stat` 一次，内容没变不读盘；
- 每次重读把 `base` 往前推，折行缓存按绝对行号存的旧键自然被淘汰，不用整表清空。

### 左栏的 `Last` 挪到右栏

左栏现在只有两块：`Users`（头像 + 账号）和 `Globals`（源 / 主题 / 布局 / Java / 内存 /
JVM / env / 窗口）。「最后启动」属于「这个实例的历史」，跟选中项一起看更合理，所以放到右栏
`Last launch  survival 3m`，位置在 `saves/mods/packs · log 2s` 那行之后、目录段之前。

## v1.22.3 改了什么（令牌过期时一步重登）

以前令牌过期又续不了，只有在 `wmcl launch` 跑起来以后才会在日志页里看到
`Token expired and there is no refresh_token; sign in again` —— 然后退回主界面、按 `L`、
再按 `⏎`。现在这件事提前到按键那一刻。

### `auth.can_renew()`

续期的前提是 **refresh_token 和 client_id 都在**（`ensure_fresh()` 的 `resolve_client_id()`
分支就是这个意思）。新增：

```python
def can_renew(account: dict | None) -> bool:
    if not account or not account.get("refresh_token"):
        return False
    try:
        resolve_client_id()
    except MissingClientId:
        return False
    return True
```

### 主界面 `⏎` 先问一句

`act_launch()` 在拉子进程之前判断 `token_remaining(acct) <= 0 and not can_renew(acct)`：

- 弹底栏 `[y/N]`：`MC token expired and cannot renew: sign in now?`
- `y` → `relogin()`：挂起界面跑 `wmcl login`（设备码流程照常显示、等 `q` 回来），成功后
  `refresh()` 并**自动接着启动**当前实例；`expires_at` 没变大（取消/失败）就停下并 toast；
- `n` → 留在主界面，toast `Sign in with a Microsoft account first · L`；
- 没配 client_id 时**不挂终端**：直接 toast
  `No client_id: set WMCL_CLIENT_ID or run `wmcl login --client-id <id>``，因为 login 缺 id 也是白跑。

### 日志页也可以就地重登

`refresh_token` 本身失效（`invalid_grant`）只有真去续才知道，`can_renew()` 猜不出来。所以
日志页底栏加了 `L login`：启动报 `sign in again` 时不用退回主界面，按 `L` 挂起登录，
回来还在日志页。

### 零碎

- 左栏账号徽标改成**过期优先播报**：`expired` 比 `unverified` 更该先说，否则用户看
  「没验证」去找 `V`，实际该去 `L`；
- `ensure_fresh()` 里没有 refresh_token 的报错补上可执行命令：`sign in again with `wmcl login``；
- 新增 `tests/test_relogin.py`：`can_renew` 的三种组合（无 refresh_token / 无 client_id /
  两者都在）+ 三段 pty（过期弹确认、答 `n` 不启动、有效令牌不打扰、答 `y` 但没 id 时点明配置）。

## v1.22.2 改了什么（修主界面 `g` 打不开日志页）

底栏一直在画 `g log`，但 `_MAIN_KEYS` 里从来没加过 `g` —— 键表是纯数据字典，漏一行
就静默没反应，`_on_key_main()` 也不会报错。现在补上 `"g": "_open_log"`：

```python
def _open_log(self) -> None:
    if self.game is None:
        self.toast(text.t("msg.no_log"))   # No game log yet: press Enter to launch an instance first
        return
    self.push("log")
```

顺手加了守护：`tests/test_text.py` 断言「底栏画出来的键都真的能用」（`HINTS_MAIN` 的每一项除
`↑↓`、`⏎`、`q` 外都必须在 `_MAIN_KEYS` 里）；`tests/test_game_log.py` 的 pty 用例改成先进主界面、
真按一次 `g` 再检查日志页，而不是构造时就 `push("log")` —— 后者绕过了按键，正好让这个 bug 漏过。

## v1.22.1 改了什么（日志自动换行 + 翻页性能）

### 超宽行折行，而不是被右框裁掉

`_wrap_log()` 按显示宽度硬折，续行缩进两格（`_LOG_INDENT = "  "`），一条记录仍然读成一条。
日志文本在 `logpipe` 里已经剥掉 ANSI，所以这里只是列宽算术，不用处理转义。

滚动单位从「逻辑行」改成「显示行」：视图位置是 `(log_line, log_seg)`（缓冲行号 + 该行第几段）。
跟尾时不再用 `total - body_h` 估算，而是从最后一行往回走 `body_h` 个显示行得到顶部位置，
所以长行折成三段时底部也永远贴着最新输出。`PgUp`/`PgDn` 走一屏显示行，`↑`/`↓` 走一格。
框角除了 `run 0:12` 还带 `行号/总行数`。

### 折行缓存

4000 行 × 160 列全量折一次实测 **84 ms**，每帧都做显然不行。所以只折屏幕上的 ~40 行，
结果按 **绝对行号** 缓存（`{绝对行号: [段...]}`）：

- `GameLog.base` 记录环缓冲已经丢掉了多少行，绝对行号 = `base + 下标`，老行被挤掉时
  缓存按 `base` 增量淘汰，不会因为下标整体前移而全部失效；
- 宽度变了（窗口拉伸）才清整表；
- 颜色判定 `_log_style()` 同一份缓存里存，一行只扫一遍。

缓存命中后单行折行 **0.02 ms**，一整屏（折行 + 写入）约 **1.5 ms**。

### flush：连续 ASCII 合一次定位

之前 `Screen.flush()` 对每个格子发一个 `\x1b[y;xH` 绝对定位（当年为了修宽字符算错宽度
导致整行偏移），满屏 ASCII 的日志页一帧就是 ~3500 个 CUP。

现在分两条路：

- **连续 ASCII**（`str.isascii()`，任何终端都是 1 列）→ 一次 `CUP` 后整段输出；
- **非 ASCII**（框线、CJK、emoji）→ 仍每字绝对定位，宽度算错的终端也不会把后面的字顶出去；
- **整行默认样式空格** → 一条 `\x1b[2K` 清行，不再写 100 个空格。

日志页翻一页的 escape 输出从 **39 KB / 3556 个 CSI 降到 5 KB / 187 个**，老机器上的手感差别
就来自这里。同时 `Screen.put_line()` 把「一行一次调用」内联成批量写，替代逐字符 `put()`。

`tests/test_ansi.py` 的残影断言同步改成「改过的行整行与缓冲一致」（内容比对比「每格都有 CUP」
更强，也不再和实现细节耦合）；`tests/test_game_log.py` 加了一段软换行 pty 用例：220 个 `A`
必须全部出现在屏上、续行缩进两格、`tail-marker` 仍贴底、`↑` 走一格。

## v1.22.0 改了什么（文案全英文化 + 删掉备用屏隔离）

### 文案：界面、CLI、报错、docstring 全英文

`wmcl/text.py` 是唯一文案源（170 条），界面本来就只有英文；这轮把余下的中文字面量补齐：
`cli`（argparse 的 help/description）、`auth`（XSTS 错误表、403/429、`token_state` 标签）、
`doctor`、`install`、`crash`、`java`、`launch`、`meta`、`instance`、`net`、`loaders`、`theme`、
`skin`、`maven`、`rules`、`_cid`、`config`、`logpipe`、`ansi`、`tui`（含全部 docstring）。

约定：**代码注释（`#`）保留中文**，字符串常量与 docstring 一律英文。扫描口径按 AST 取
`Constant(str)`，非注释行零 CJK 才算通过：

```bash
python3 - <<'EOF'
import ast,pathlib,re
CJK=re.compile('[\u4e00-\u9fff]')
for p in sorted(pathlib.Path("wmcl").glob("*.py")):
    for n in ast.walk(ast.parse(p.read_text())):
        if isinstance(n,ast.Constant) and isinstance(n.value,str) and CJK.search(n.value):
            print(p.name, n.lineno, n.value[:40])
EOF
```

测试里断言旧中文文案的几处（`accounts_store` / `auth_throttle` / `instance_defaults` /
`theme` / `verify`）同步改成英文子串断言。

### 删掉「挂起终端 + 备用屏隔离」这条老路

v1.20.1 那套 `isolate_logs` / `keep_alt` 已被 v1.21.0 的日志页取代，两条路并存只会让
`Term` 的状态机多出一个分支。现在：

- `Term.suspend()` 回到单路径：发 `?25h`、离开 `?1049`、恢复 termios。文件管理器（yazi /
  ranger / lf / mc / nnn / vifm）和 `$EDITOR` 自己的 `?1049h/l` 不会再嵌套；
- `resume()` 也只剩「进备用屏 + 擦干净」一条；
- `tui.external()` 不再读 `isolate_logs`，`act_launch()` 只剩「后台拉起 + 进日志页」，
  `game_log_in_tui=false` 的回退分支删除；
- `config.DEFAULTS` 与 `SETTINGS_KEYS` 去掉 `isolate_logs`、`game_log_in_tui`；旧
  `settings.json` 里残留这两个键会被 `load_settings()` 直接忽略，不用手工清；
- `tests/test_term_alt.py` 随特性删除，`clear_on_exit`（默认 `false`）保留，只用于少数
  需要抹掉主屏的场景。

## v1.21.0 改了什么（游戏日志进 TUI）

### 为什么

上一版把日志赶进备用屏，退出时一擦就干净了——但代价是**看不了**：备用屏没有回滚缓冲，
`Saving chunks` 里夹着的 `ERROR` 一闪即逝，崩了只能去翻 `logs/latest.log`。

正解不是「怎么把终端擦干净」，而是**根本不让子进程碰终端**。

### 做法

`wmcl/logpipe.py`：`Popen(stdout=PIPE, stderr=STDOUT, bufsize=0)` + 一个读线程，
按行灌进 list（`MAX_LINES=4000`，超了从头部批量删）。

```python
g = GameLog([sys.executable, "-m", "wmcl", "launch", dir], env=env, cwd=ROOT)
g.rev        # 每次追加自增，界面比对它决定要不要重绘
g.window(n)  # 取尾部 n 行；不整份复制
g.alive / g.rc / g.elapsed()
```

细节都在收的时候处理掉了：

- **`\r` 和 `\n` 都算断行**。安装进度条那种原地重画的东西于是变成一条条独立行，5% 和 100%
  不会叠在一起。副作用是进度会占几行——可接受，比留在屏幕上乱窜强。
- **剥 ANSI**：子进程的颜色不可信（管道里 log4j 也不带色），颜色统一由界面按级别上：
  `ERROR`/`FATAL`/`Exception` → 红色，`WARN` → 黄色，其余原色。
- **子进程不再是 tty**，所以 `wmcl` 自己的进度条走 `isatty()` 的假分支——每 10% 打一行，
  正好适合纵向滚动。

界面上：`⏎` 不再挂起终端，而是 `start_game()` 后台拉起并直接进日志页。

```
╭─ Game log · 生存服 ────────────────────────────────────────── run 0:12 ──╮
│ [12:00:00] [main/INFO]: Loading Minecraft 1.21.1 with NeoForge 26.2     │
│ [12:00:02] [Render thread/INFO]: OpenGL debug message, id=...           │
│ [12:00:09] [main/ERROR]: Failed to load mod X                           │
╰─────────────────────────────────────────────────────────────────────────╯
 ↑↓ scroll  PgUp/PgDn page  f follow  h back  q quit
```

- 跟尾（`follow`）默认开：新日志来了自动滚到底；
- 往上翻一下自动 `follow=false`，`f` 切回来，`End` 也回尾；
- `h` 回主界面，`q` 退出程序；
- 框右上角是状态：`run 0:12` 跑着 / `exit 0` 已退出；
- 主界面右栏「Instance」框角也带同一个状态，中栏底栏加了 `g log`。

### 不挂终端了，运行中的 TUI 也能用

`run()` 的轮询从固定 0.5s 改成「有游戏在跑就 0.15s」，每帧 `_pump_game()` 比一次 `rev`，
有新增才 `scr.invalidate()`。所以游戏窗口在前台跑着，切回终端按 `g` 照样能看实时日志，
不会卡在一个同步 `subprocess.call` 里。

### 退出与配置

`q` 退出界面**不杀游戏**：`wmcl launch` 是独立进程，父进程退出后 Java 照常跑；这里只把管道
读端关掉，Java 对 EPIPE 是静默的。

日志只有一条路径：进 TUI。`game_log_in_tui` 与 `isolate_logs` 这两个开关在 v1.22.0 已删除。

## v1.20.1 改了什么（清屏只针对游戏日志）

### 问题

v1.19.18 的清屏是「退出时把主屏擦掉」(`2J`)。它确实让提示符回到顶行，但顺带把**用户的 shell
历史**也擦了——你要的只是「游戏日志别糊在提示符上」，不是把整块屏重置。

### 做法：把日志关进备用屏

以前 `external()`（启动游戏、安装、拉版本）是 `suspend()` **退出**备用屏 → 子进程在**主屏**上
刷日志 → 退出 wmcl 时 `2J` 去补。日志本来就不该落在主屏上。

现在 `Term.suspend(keep_alt=True)`：**不离开备用屏**，只把备用屏清一遍把光标丢回 (1,1)，
子进程的所有输出（Java 的 `Saving chunks`、安装进度）都写在备用屏里。回来时
`resume()` 擦掉这块备用屏继续画界面；退出 wmcl 才 `?1049l` 切回主屏——主屏从头到尾没被
写过一个字节，shell 历史、上一条命令的输出、你的 `git status` 全都在原位。

```python
# ansi.Term
def suspend(self, keep_alt=False):   # keep_alt=True：留在 1049，只 2J+H
    write("\x1b[?25h")
    if self._alt:
        if keep_alt: write("\x1b[2J\x1b[H")
        else:        write("\x1b[?1049l"); self._alt = False
```

`resume()` 判断 `self._alt`：还在备用屏就只擦不复位，避免第二次 `?1049h` 覆盖掉光标保存点
（那会让 `?1049l` 恢复到错误行）。

### 配置

`settings.json` 新增 `isolate_logs`（默认 `true`）：

- `true`：日志隔离在备用屏，退出回到干净的 shell。**日志不会进 scrollback**（备用屏没有回滚
  缓冲），想留存请看实例目录的 `logs/latest.log`，MC 自己会写。
- `false`：退回 v1.19.18 行为，日志落在主屏、滚轮可翻；这时把 `clear_on_exit` 设 `true`
  才能让提示符回到顶行。

> v1.22.0 起整条 `keep_alt` / `isolate_logs` 路径已删除，本节仅作历史记录。

`clear_on_exit` 默认从 `true` 改成 `false`——隔离开着的时候再清一次主屏纯属误伤。

**例外**：文件管理器（`yazi`/`ranger`/`lf`/`mc`/`nnn`/`vifm`）仍走 `suspend()` 的旧路径。它们
自己会切 `1049`，我们赖在备用屏里会被它们的 `?1049h/l` 嵌套，光标保存点就乱了。

## v1.20.0 改了什么（删掉双语，界面只留英文）

i18n 那一套全删了：`ZH` 表、`detect()` 读 `LANG`、`settings.json` 的 `lang` 键、
`set_lang()`，以及 TUI 里两处按语言重设文案的调用。现在：

- 文案只有英文，集中在 `wmcl/text.py` 一张 `T` 表（161 条），`t()` / `tf()` 读它；
- `config.SETTINGS_KEYS` 里不再有 `lang`，老 `settings.json` 里那个键会被严格过滤掉；
- `tests/test_text.py` 替掉了 `test_i18n.py`，断言改成「值里没有中文」「`tui.py` 没有中文
  字面量」「代码里写的 key 都在表里」「快捷键裁剪规则」。

**全英文顺带把宽度的不确定性去掉了**：UI 文案都是半角，`len()` 就是列数。`dwidth` 只剩
一个用处——用户数据（实例名、路径）可能含中文。所以布局和边框快捷键的宽度都可以直接算，
不用再为「这条是中文所以占两列」写防御。

**给边框快捷键铺路**：原来裁剪逻辑长在 `TUI.hints()` 里，和屏幕写入缠在一起。现在拆成

```python
runs = hint_runs(HINTS_MAIN, width)     # 纯数据：裁到 width 列，放不下就停
w = hint_width(runs)                    # 这组占多少列（不含两侧留白）
tui.draw_hint_runs(x, y, runs)          # 画在任意 (x, y)，返回下一个空列
```

底栏还调这三个，将来要贴到框的顶边或底边上，`_box` 里算好 `x = w - 3 - hint_width(runs)`
直接调 `draw_hint_runs` 就成，不用再写一遍定位算术。

**还没做的**：`cli.py`（97 条）、`auth.py`（54）、`install.py`（27）、`doctor.py`（47）
等模块里给终端看的错误/日志消息仍是中文——它们不走 TUI 布局，跟这批改动无关，但是
「只留英文」的最后一块。要一起英文化，得先定「`wmcl list` 这类子命令输出算不算界面文案」。

## v1.19.21 改了什么（界面文案改成 key 表，去掉中文硬编码）

原来 `i18n.t()` 拿中文原文当 key：`i18n.t("用户")`，英文靠一张 `"用户" → "Users"`
的表翻。毛病是改一句措辞要同时改代码和翻译表、两边必须一字不差，差一个空格就静默
退回中文；代码里也散着一堆中文常量（`_LOADERS` 的 "原版（不装加载器）"、`"存档{n}"` 这种）。

现在两件事：

- `i18n.ZH` / `i18n.EN` 两张 key 表，键是 `域.语义`——`left.user`、`msg.installed`、
  `hint.pick_short`。代码里只剩 `i18n.tf("msg.installed", name=..)`。
- 关联常量也 key 化：`_LOADERS` 存 `"loader.vanilla"`，底栏 `HINTS_MAIN` 存
  `("⏎", "act.launch_short")`，`_hints` 渲染时再查表。

`t()` 的兜底是「查不到就原样返回」：还没迁移的老调用（直接传中文串）照旧工作，
所以迁移可以一块一块做，不会因为漏改一处就崩或者把 `msg.installed` 漏到屏幕上。

**验证方式**是 AST 扫源码，不靠人眼：`tests/test_i18n.py` 断言 `wmcl/*.py` 里
`i18n.t("...")` 的参数没有一个是中文、`ZH`/`EN` 键集合相等、代码里写到的每个 key
都能在表里查到（拼错 `msg.installd` 会直接失败，而不是界面上显示个 id）。

范围说明：这一步只做了 TUI（`tui.py` 全部文案 + 底栏 + 加载器选项）。`cli.py` 的
`wmcl list/launch` 输出、`auth/install/meta` 抛的错误消息仍是中文字面量——那些要走
英文得先决定「CLI 输出跟不跟界面语言」，不是纯机械替换，留到下一步。

## v1.19.20 改了什么（底栏快捷键改成 btop 式高亮）

底栏原来是一整串灰字：`↑↓ 选择  ⏎ 启动  l 目录  m 模组 …`，键和说明一个色，
得逐字找哪里是键、哪里是说明。现在照 btop 的做法拆成两段着色：

- 键名用标题色（青色 + 粗体，`#00d7d7`）；
- 说明用次要文字灰（`#808080`）；
- 项间留两列，整体左起第 2 列。

排不下不再换一套短文案，而是**从尾巴上砍**——`HINTS_MAIN` 的元组顺序就是优先级，
窄屏自然就只剩 `↑↓ 选择 ⏎ 启动 q 退出 N 新建 l 目录 m 模组` 这几项。模组视图的底栏
（`j/k 选择  空格 启用/禁用  l 目录  h 返回  q 退出`）走同一套渲染。

键的字母本身不翻译，说明走 `i18n.t`（`选择 select / 目录 Folder / 账号 Accounts`）。
`test_tui` 加了一条断言：底栏 `↑` 之前必须出现 `38;2;0;215;215`，防止有人把这行改回整串灰字。

## v1.19.19 改了什么（左右两栏各拆成两个框）

一块框里塞三四种东西，标题只能叫「用户」「配置」，等于什么都没说。现在：

- 左栏 → 上「用户」（头像 + 账号状态），下「全局配置」（源/主题/布局/Java/内存/JVM/env/窗口，
  末尾一行 `最近 生存服 4s`）；
- 右栏 → 上「实例信息」（版本/名称/类型/内存/Java/JVM/env/存档数/目录/最近日志），
 下「模组信息」（启用 3/4，清单里禁用的打 `×`），标题右上角直接给启用比例。

高度不是写死的：`hb` 矮到放不下就退回一整框，宁可少一个框也不把内容压成两层边框。
实例信息框给到 `min(21, hb-7)`，剩下的归模组框（不足 5 行就不开）。拆框的同时几段注水内容被压缩：

- `最近启动` 从两行改成一行（`生存服 3h`，时间用 `36s/12m/3h/2d` 的紧凑写法）；
- `env` 从「小节标题 + 三行」压成一行（一条原样写 `env KEY=V`，多条只报个数）；
- `存档/模组/包 + 日志多久没动` 合并成一行；
- 目录、最近日志这两段在框底放不下时**整段不画**——原来会留一个光秃秃的「最近日志 ───」标题。

模组清单按 `mods/` 的 `mtime_ns` 缓存，每帧不重扫目录；它和模组视图用的 `self.mods` 是两份数据，互不影响。

## v1.19.18 改了什么（退出时清屏）

从游戏/安装这类子进程回来，主屏上堆着 Java 日志；按 q 退出 TUI 后提示符就糊在最后一行下面，得手动 `clear`。
现在 `Term.leave()` 在切回主屏之后补一次 `\x1b[2J\x1b[H`：可视区擦干净，**不发 `3J`**，往上滚还能翻到原始日志。

只擦不丢信息：子进程非 0 退出时，回界面后用一个 toast 报「游戏退出（码 1）」；异常崩溃不清屏，
traceback 原样留在屏幕上。`settings.json` 新增 `clear_on_exit`（默认 `true`），想看日志就设 `false`。
（v1.20.1 起默认改成 `false`，见上方「清屏只针对游戏日志」——主屏已经不脏，不需要这一下。）

顺带修一个静默坑：子进程跑完等 q 之前先 `tcflush` 掉输入缓冲——原来启动阶段敲过的回车会立刻满足
`os.read`，「等 q 回到界面」其实一秒都没等就闪回去了。

## v1.19.17 改了什么（账号验真：手改 accounts.json 不再能通过）

**问题。** v1.19.0 删掉了离线启动，但 `accounts.json` 是普通 JSON，手写一条
`access_token` 非空、`expires_at` 在未来的记录，`ensure_fresh()` 会直接当缓存命中放行，
界面上还显示一个正常的账号名和剩余时间——等于从数据层把删掉的那条路又开了回来。

**做法（L2）：服务端说有才算有。**

- `verify_account()` 首次 / 超窗口时调一次 `GET /minecraft/profile`，除了验令牌有效性，
  还核对返回的 `id` 与本地 `uuid` 是否同一个——顺手堵掉「改 uuid 冒充别人」；
- 通过后写入 `verified_at` 和 `verify_sig`。签名是 HMAC-SHA256，消息串是
  `uuid|access_token 前 32 字符|verified_at`，密钥由机器标识（`/etc/machine-id`、
  Windows `MachineGuid`、macOS `IOPlatformUUID`）加内置盐现算，**不落盘**；
- 于是手改任何一项，签名都对不上，账号立刻退回「未校验」；拷走 accounts.json 换机器同理；
- 断网不算否决：令牌还没过期就继续用缓存启动，但状态记为 `offline`，界面标「未校验」；
  只有 401/403 才是真的拒（令牌伪造或已被吊销）。

**界面不再撒谎。** 左栏账号徽标只有签名有效时才显示「正版 ✓ 1h59m」，否则显示
「未校验 · 按V」，且**不联网取皮肤**（否则塞个别人的 uuid 就能把别人的头像画出来）。
按 `V` 手动强制校验一次，失败会 toast 出原因，并在 `refresh()` 后立刻变灰。

**配置。** `settings.json` 新增 `verify_window`（秒，默认 43200 = 12 小时）。
窗口内启动不再请求 `/minecraft/profile`；设为 `0` 则每次启动都验。代价是启动多一次
约 200ms 的 HTTPS 请求，换来的是「本地文件不再能凭空造出一个账号」。

**它不是万能的。** 攻击者能改源码——这层只能让默认路径不可伪造，挡不住自己 fork 一个
离线启动器。但那时责任在 fork 的人，不在本项目。

## v1.19.0 改了什么（合规清理：只留微软登录一条路）

针对 Mojang AppID 审核的整改，改动集中在「身份从哪来」。

**1. 删除借用来的 client_id。** 原来内置的是别的开源启动器公开的 id，属于借用应用身份。
现在内置位只放**你自己**的 id，且是混淆存放（不是加密）：用
`python3 contrib/embed_client_id.py <client_id>` 注进去，默认是空的。
优先级仍然是 `--client-id` > `WMCL_CLIENT_ID` > 内置值，都没有就拒绝登录，
并打印注册 Azure 应用 → 提交 AppID 审核（`aka.ms/mce-reviewappid`）的步骤。

**2. 删除离线启动。** `wmcl launch --offline` 没了；`launch.build_command()` 在没有
`access_token` 时直接抛 `RuntimeError`；`settings.json` 里的 `username` / `uuid` /
`access_token` 三个字段连同实例级 `--username` 一起移除。刷新令牌失败也不再降级成
「离线身份」，而是报错让你重新 `wmcl login`。TUI 里没登录时按 ⏎ 会直接提示，不再挂起终端。

**3. 文案与名字。** 左栏的「离线」改成「未登录」；品牌名统一成 `WMCL`，`Wow! Minecraft Launcher`
这个名字从标题、CLI 描述、TUI 顶栏、pyproject 描述里全部退场，Minecraft 只以描述性引用的形式出现。

**4. 自查工具。** `contrib/check_appid.py`：Mojang 不提供查询接口，只能拿 client_id 真走一遍链路
看最后一步怎么回。

```bash
# 只查 Azure 应用本身还在不在（只发设备码，不轮询、不产生令牌）
python3 contrib/check_appid.py <client_id> --device

# 走完整链路：OAuth → XBL → XSTS → login_with_xbox，看 Mojang 白名单判定
python3 contrib/check_appid.py <client_id>

# 同上，并把刷新后的 refresh_token 写回 accounts.json（避免本地账号掉线）
python3 contrib/check_appid.py <client_id> --save
```

判读就是两个点：第 0 步 400 说明 Azure 应用没了（`AADSTS700016` / `700038`）；
第 4 步 403 `Invalid app registration` 说明不在白名单——注意 Mojang 对「没批」和「被标记」
返回同一句，客户端分不出来。

---

## v1.18.3 改了什么（模组实例的 Java / jar 误判）

两个都是误报，跟「实际能不能跑」无关，但看界面会以为坏了。

**1. 类型行的 `jar✗`。** NeoForge / Fabric 的版本目录里没有自己的 client jar，
它靠版本 json 的 `inheritsFrom` 指向原版，最后用父版本的 jar。原来的判定只看
`versions/<id>/<id>.jar`，模组实例必然显示 `jar✗`。现在沿 `inheritsFrom` 链往上找，
找到任何一个 `.jar` 就算有。

**2. 右栏 Java 只写「自动」。** 不知道到底会用哪个 JDK，手动装的 JDK 到底吃没吃上也看不出来。
现在显示解析结果：

- `Java  ~/jdk-25/bin/java`：`java_path` 指定的路径
- `Java  自动 · runtime/jdk-25`：用本地池里下过的
- `Java  自动 · /usr/bin/java`：系统 java，且版本满足该实例要求
- `Java  自动 · 将下载 JDK 25`：系统 java 版本不够，启动时会下，标黄
- `Java  不存在：/path`：`java_path` 指的文件找不到，标黄

**3. `java_path` 的写法放宽了。** 原来直接 `Path(raw)`，写 `~/jdk-25/bin/java` 因为不展开
`~` 会判成「不存在」，写 `~/jdk-25` 会把目录当可执行文件塞进命令行。现在先 `expanduser`，
如果给的是目录就自动补 `/bin/java`。`doctor` 也走同一套解析。

顺带把 `java -version` 的解析改成兼容不带引号的形式（`version 25.0.1` 也能认）。

---

## v1.18.2 改了什么（文件管理器可以用 `$FILE_MANAGER` 指定）

`l` 原来写死按 `yazi` → `ranger` → `lf` → `mc` 的顺序探测，你机器上装了什么就用什么，
没得选。现在跟 `$EDITOR` 一个套路：

```bash
export FILE_MANAGER=yazi                 # 就用 yazi，加 -a 之类的参数一起写
export FILE_MANAGER='yazi --no-cwd'      # shlex 拆分，空格分隔即参数
export FILE_MANAGER='yazi --at={dir}'    # {dir} 会被换成目标目录
export FILE_MANAGER=thunar               # 图形文件管理器也行
```

规则：

- 设了 `FILE_MANAGER` 就用它，**没写 `{dir}` 占位符时把目录作为最后一个参数追加**；
- 找不到这个可执行文件时底栏提示 `找不到文件管理器：<命令>`，不会静默失败；
- 自己显式指定的命令**一律按「挂起界面、等它退出」处理**——你要看完再回来，而不是像
  `xdg-open` 那样甩个窗口就走；
- 没设就退回原来的探测链，最后才是 `xdg-open`。

主界面 `l` 打开实例目录，模组界面 `l` 打开 `mods/`，两处共用同一个函数，配置一次都生效。

---

## v1.18.1 改了什么（长任务回界面改按 q）

游戏退出后那句「exit code 0, press Enter to return…」得敲一次回车，多一个动作。
改成读单字符：`termios.setcbreak` + `os.read(fd, 1)`，只认 `q` / `Q` / `Ctrl-C`，
其他键忽略，不触发也不回显。非 tty（重定向到文件之类）自动退回 `input()`，
不然脚本化调用会卡住。

同一个 `_wait_q()` 也用在登录、安装这些 `pause=True` 的挂起调用上。

---

## v1.18.0 改了什么（vim 键位 + 模组界面）

底部那行提示以前是「⏎ / l 启动」，`l` 既是启动的别名，又没别的地方去。现在改成一套
vim 风格的移动语义，`l` 专门管「往下钻」，`h` 专门管「往回退」：

| 键 | 作用 |
| --- | --- |
| `j` / `k` | 上下选实例（原 `↑↓` 不变，两套并存） |
| `l` | 打开选中实例的目录：挂起界面，在实例目录里跑 `yazi`（没有就依次找 `ranger` / `lf` / `mc`，都没有就 `xdg-open`） |
| `m` | 进该实例的模组列表 |
| `h` | 回上一级：模组界面 → 主界面；主界面再按就提示「已经在主界面」 |
| `⏎` | 启动实例（`l` 不再兼任启动） |

模组界面是同一套键位：`j/k` 选、`空格` 或 `D` 把 `foo.jar` 与 `foo.jar.disabled` 互换
（这就是启用/禁用的全部机制，NeoForge 不认 `.disabled` 后缀的 jar）、`l` 打开 `mods/` 目录、
`h` 回主界面。改完立刻重扫目录，文件大小和启用状态一起刷新。

界面不是弹层而是视图栈（`self.stack`），`h` 就是 `pop()`；以后再加「存档列表」之类的
子界面只要 `push("xxx")`，回退逻辑复用同一套。

---

## v1.17.1 改了什么（下载复用连接）

你说「并发 24 下载 assets 还是有点慢」，我拿 1.21.1 的资源索引做了对照基准：
同一批 200 个小对象（16MB，平均 80KB）、同一台云主机、同一条代理线路，
只换 `wmcl/net.py` 里的取字节方式。

```
每文件新建连接（v1.17.0）   24 并发    65.8s   3.04 文件/s   0.25 MB/s
复用连接（v1.17.1）         24 并发    33.7s   5.94 文件/s   0.49 MB/s
```

**1.95 倍，并发数没动。** 原因很直白：资源对象是几千个几十 KB 的小文件，
原来的 `urllib.request.urlopen(url)` 每个文件都用一条新连接——TCP 握手、TLS 握手
（走代理还要先 CONNECT 一次）全都要重来。延迟占大头的时候，把连接复用起来
比再加线程划算得多。

- `wmcl/net.py` 新增 `_KeepAlive`：线程内的连接池，按 `(scheme, netloc)` 缓存
  `http.client.HTTPSConnection`，**每个工作线程一条连接下几千个文件**。
- 代理照样认：`https_proxy`/`http_proxy` 用 `set_tunnel` 走 CONNECT，
  `no_proxy`（含 localhost/127.0.0.1）直连；代理带用户名密码时补 `Proxy-Authorization`。
- 301/302/303/307/308 在池内自己跟（最多 5 跳），换了 host 就换连接。
- `Connection: close`、服务端 `will_close`、读到一半断流、状态码 ≥400：
  一律 `drop()` 掉这条连接，下次重新握手，不会把坏连接借给下一个文件。
- 续传（`Range`）逻辑不变，`resp.status != 206` 时自动退回整文件重下。
- 默认并发仍是 **24**：实测 32 并发 5.60、48 并发 5.56 文件/s，都比 24 略低——
  这条代理线路的天花板在 5~6 文件/s，加线程只是互相挤。你家宽带不是这个量级，
  带宽够就继续用 24；想试 `WMCL_WORKERS=32` 随时可以。

顺带量了旧实现加并发能追到多少：

```
旧实现 48 并发    40.5s   4.94 文件/s   （加一倍线程，才勉强接近新版 24 并发）
新版   48 并发    35.9s   5.56 文件/s
```

也就是说，以前「多开线程」其实是在用握手开销换吞吐，现在这条路不需要了。
`tests/bench_assets.py` 留着，改下载层前后跑一遍就能看出有没有退化：

```
python3 tests/bench_assets.py 200 24 48
```

---

## v1.17.0 改了什么（三栏权重可调、去掉旧配置兼容、包体变小）

**1. 三栏宽度改由 `settings.json: columns` 控制**：`[左, 中, 右]` 三个权重，默认 `[1, 2, 2]`。

```json
{ "columns": [1, 2, 3] }
```

- 按权重分，但每栏有最小宽度（左 18 / 中 20 / 右 30 列，80 列终端右栏放宽到 26），
  算出来不够就先把它钉在最小宽度，剩下的列在其余两栏里按权重重新分，不会出现中栏被右栏反超。
- 写 `0` 就隐藏该栏：`[0, 2, 1]` 只剩实例 + 配置，`[1, 2, 0]` 只剩用户 + 实例。
  中栏是主体，权重 0 会被抬到 1。
- 窗口太窄（连最小宽度之和都放不下）时仍然先砍右栏、再砍左栏，56×14 是能用的下限。
- 改完在 TUI 里按 `e` 保存退出就生效，左栏「布局」一行显示当前权重（`1:2:2`）。

**2. 不再兼容旧版实例配置**：`instance.json` 按当前结构严格读——

- 有配置文件就只看它的 `version`；缺 `version` 就是坏实例，右栏直说「版本缺失」，
  不再拿目录名当版本兜底（复制这种实例会直接报错，提示先 `wmcl instance set` 修好）。
- `null` 和旧掉的 `jvm_args` 键读出来就当没有（等于沿用全局），不会再做「null 表示继承」的转换。
- `settings.json` 也只认当前这 11 个键，旧版残留的 `ms_client_id` 之类不会被读进内存。
- 没有 `instance.json` 的目录仍按目录名指向同名版本 —— 那是 `wmcl launch <版本>` 的路径，
  不是旧配置兼容。

**3. 包体变小**：发布 zip 不再带 `tests/`（沙箱里的构建残留 `build/`、`*.egg-info` 也会清掉），
130KB → 110KB 左右。源码仓库里的 `tests/` 一个没少。

---

## v1.16.0 改了什么（只留 TUI、左栏收窄、配置项精简）

**1. 移除 GUI**：`gui.py` 删掉，`pyproject.toml` 里的 `gui` extra 和 PyQt6 依赖一起去掉，
`requirements.txt` 现在只剩一句「零依赖」。CLI + 自绘 TUI 是唯一界面，`pip install` 之后
不会再有 Qt 相关的东西。

**2. 左栏「用户」收窄**：原来固定 28 列（内宽 24），实际只用到 6 列键 + 12 列值，
空出来的四列白占地方、把实例列表挤窄了。现在按窗口宽度分档：

| 终端宽度 | 左栏 | 中栏（实例） | 右栏（配置） |
| --- | --- | --- | --- |
| ≥130 | 22 | 剩余 | 38 |
| ≥110 | 22 | 剩余 | 36 |
| ≥96 | 22 | 剩余 | 34 |
| <96 | 18–20 | 剩余 | 30，放不下就不显示 |

键列宽按当前语言算（中文「主题/内存/窗口」、英文 `Theme/Memory/Window`），
窄到内宽不够时优先砍右栏，再砍左栏。

分档一律按终端真实列数判断。之前拿 `列数-1` 去比，80 / 96 / 110 / 130 这些整列会
各掉一档（80 列本该 20 宽，实际给 18）；56×14 还会误报「窗口太小」。
（这套固定分档在 v1.17 换成了 `columns` 权重，见上一节。）

顺手修了矮窗口的一个崩：右侧「内容」段因为高度不够被跳过时，日志路径没赋值，
底下的「最近日志」引用它，整块右栏变成「读配置出错：UnboundLocalError: log」。
现在日志路径提前定好，6 行高的右栏也正常。

两类布局问题都进了 `tests/test_tui.py`：130/100/96/80/56 五档断言左栏宽度、
断言不误报窗口太小、断言右栏不出现「读配置出错」。

**3. 全局配置去掉 `ms_client_id`**：自建 Azure 应用要先进 Minecraft 的 AppID 白名单
才放行，写进配置只会让人以为「填了就能用」，反而更容易撞 403。client_id 的来源固定为
`--client-id` > `WMCL_CLIENT_ID` > `wmcl/_cid.py` 里的混淆内置值（默认空，需要自己注入）。
`wmcl accounts` / 令牌缓存不受影响：`accounts.json` 从 v1.19.16 起只存令牌本身，不存
client_id——refresh_token 本来就只认签发它的应用，把 id 写下来只是留痕。续期时按
`--client-id` > `WMCL_CLIENT_ID` > 内置值重新解析；解析出来的 id 与令牌不匹配时，
会提示重新登录。

**4. 实例配置去掉 `jvm_args`，其余项默认值不再写 `null`**：新建实例时，
`memory_min / memory_max / width / height / java_path` 直接写成**当时全局配置的值**（`username` v1.19.0 起已移除），
打开 `instance.json` 就知道实际在用什么，不用两边对照。实例级只保留
`jvm_args_extra`（追加在全局 `jvm_args` 之后），`wmcl instance set --jvm` 随之删除，
`--extra-jvm` 保留。老文件里的 `null` 仍按「沿用全局」处理，不会因为升级变行为。

`tests/test_instance_defaults.py` 把这几条都钉住了：默认值跟着全局走、键里没有 `jvm_args`
也没有 `null`、老文件的 `null` 仍沿用全局、全局 `jvm_args` + 实例 `jvm_args_extra` 的拼接顺序、
settings 里没有 `ms_client_id`、`--client-id` 仍然优先。

```
{
  "version": "1.21.1",
  "name": "1.21.1 模组服",
  "memory_min": 2048,
  "memory_max": 6144,
  "jvm_args_extra": ["-XX:+UseG1GC"],
  "env": {"MESA_DEBUG": "1"},
  "java_path": "",
  "width": 1280,
  "height": 720,
  "username": "Player"
}
```

---

## v1.15.2 改了什么（修 pip 打包：版本落成 0.0.0）

`pyproject.toml` 里写了 `dynamic = ["version"]`，却没配 `[tool.setuptools.dynamic]`。
老的 setuptools 会直接报 `No configuration found for dynamic 'version'`，而 setuptools 84
更阴——它不报错，默默把版本写成 `0.0.0`，于是 `pip install .` / `pipx install` 出来的包
元数据是 `wmcl 0.0.0`（虽然 `wmcl --version` 还读 `__init__.py`，显示正常，很容易看漏）。

改动：

1. 补上唯一版本来源：
   ```toml
   [tool.setuptools.dynamic]
   version = { attr = "wmcl.__version__" }
   ```
2. `license = { text = "MIT" }` 换成 PEP 639 的 `license = "MIT"`（表格形式在 setuptools
   77+ 已弃用，84 上每次构建都刷警告）；`build-system.requires` 相应提到 `setuptools>=77`。
3. `requirements.txt` 里那句「TUI 用标准库 curses / Windows 要 windows-curses」是 v1.13
   之前的老话，删掉——TUI 早就改成自绘 ANSI 了。
4. 新增 `tests/test_packaging.py`：直接调 setuptools 后端生成 dist-info，断言版本等于
   `wmcl.__version__`、不是 `0.0.0`、21 个模块都进 SOURCES、入口点是 `wmcl.cli:main`、
   核心依赖为空、没有任何额外依赖。

（zip 包本身一直是完好的：46 个文件、`bin/wmcl` 与 `install.sh` 的 +x 位都在、解压即跑。
如果你遇到的是别的现象，把报错贴给我。）

---

## v1.15.1 改了什么（装加载器不再多出一个原版实例）

你 N 选 `1.21.1` + NeoForge，装完列表里除了 `neoforge-21.1.268` 还多一个 `1.21.1`；
`26.2` 同理。原因不在向导，在 `install_vanilla()` 的收尾：它无条件
`instance.ensure(vid)`，而装 Fabric/NeoForge 时第一步就是 `install_vanilla(mc)` 装底座。
于是底座建了实例，加载器又建一个，向导按「版本目录差集」只改名了加载器那个，
原版那个就留在列表里了。

改法：

1. `install_vanilla(..., make_instance: bool = True)`：装加载器时传 `False`，只落版本文件
   （json/jar/libraries/assets），不建 `instances/<mc>/`；`wmcl install <原版>` 行为不变。
2. 向导收尾不再只看「新出现的版本目录」，而是只看**这次真的建出了 `instance.json`** 的
   版本（`instance_cfg.path(v).exists()`），从根上避免把底座当成本次新建的实例。

已经多出来的那几个空实例不会自动删（怕删到你放进去的存档/mods）。它们目录里只有一个
`instance.json`，TUI 里选中看右栏「存档0 模组0 日志 无」就能确认，按 `D` 或
`wmcl instance rm 1.21.1 --yes` 删掉即可。

新增回归测试 `tests/test_instances_side_effect.py`：`make_instance=False` 不建实例、
`True` 照建、Fabric 安装传的是 `False`。

---

## v1.15.0 改了什么（配色交给 noctalia，头像改纯黑/品红）

两件事：TUI 的调色板不再写死，可以跟着 noctalia 当前 palette 走；未登录时的占位头像换成
`black #000000` + `magenta #f800f8`。

**头像**：`skin.CHECKER_DARK = (0, 0, 0)`、`CHECKER_LIGHT = (248, 0, 248)`，仍然纯本地、
不联网、不随 uuid 变。`tests/test_tui.py` 里写死旧 RGB 的两条断言同步改掉。

**主题**：`ansi.py` 新增 `set_palette(roles)`，内置一份 RGB（= 原来 256 色那组，观感不变），
换色时重绑 `TITLE/OK/WARN/ERR/MUTED/LABEL` 六个常量。真彩色出 `38;2;r;g;b`，256 色终端
自动降 `38;5;n`，16 色终端退回索引色。`theme.py` 负责读盘、解析、失败兜底。

`settings.json` 多一个 `theme` 键：

```json
"theme": "default"            // 内置配色
"theme": "noctalia"           // 读 $XDG_CONFIG_HOME/wmcl/palette.json（默认 ~/.config/wmcl/palette.json）
"theme": "/绝对路径/palette.json"  // 直接指文件
```

读不出来（没文件 / 坏 JSON / 一个角色都认不出）不崩：退回内置配色，左栏「主题」值后面带
` !`，底部提示一次。文件 mtime 变了（noctalia 重新渲染过）1.5 秒内自动跟上，也可 Ctrl-R。

角色映射（自家 palette 格式，缺的沿用内置）：`terminal.normal.cyan → title`、
`magenta → accent`、`green → ok`、`yellow → warn`、`red → err`、`bright.black → muted`、
`terminal.foreground → label`；没有 `terminal` 段时退到 `mPrimary/mSecondary/mTertiary/
mError/mOutline/mOnSurface`，连黄色都没有就把 ok 提亮 35% 当 warn（否则成功和警告一个色）。

---

## v1.14.2 改了什么（撤回我自己埋的回归）

你说得对，v1.14.0 之前装得好好的。问题出在我「省 3.6 秒」的那一步：

老代码取资源索引时先撞 `bmclapi2.bangbang93.com/assets/indexes/17.json`（这个路径是 404），
退避之后回落到官方 `piston-meta`。**它拿的是官方那份**，所以从来没出过事。
v1.14.0 我改成直接走镜像的 `/v1/packages/<sha1>/17.json`，快是快了，但 BMCLAPI 那份
`17.json` 当时是**过期副本**：比官方多一个 `a76c13da…`，而这个对象服务器上根本不存在
（官方索引里查不到，我以为是你本地缓存脏了）。于是任务表里多出一个永远 404 的条目，
整批失败，安装退出。

**改法：不再相信任何一方的缓存，按 URL 自带的 sha1 验内容。**

1. 资源索引和版本 json 的 URL 里本来就有 `/v1/packages/<sha1>/`，现在下载后先算 sha1，
   对不上就判定这个源给了过期副本，直接换下一个候选。镜像快就继续用镜像，只是不再盲信。
2. 本地缓存被污染的自愈：下载失败 → 删掉 `assets/indexes/17.json` → 按 sha1 重拉 →
   只补真实存在的条目；那个幽灵条目打印「在官方索引里不存在，忽略：misc/xxx」后跳过，
   安装继续跑完。你机器上那份带 `a76c13da…` 的缓存会被这一步自动换掉。
3. v1.14.1 里另外两条是对的，保留：官方兜底地址是 `resources.download.minecraft.net`
   （`piston-data…/v1/objects/` 从来不提供资源 blob，所以以前一旦镜像缺件、兜底必 404）；
   单个对象缺失不再中断安装。

## v1.14.1 改了什么（修资源 404 装不下去）

真机上 `wmcl neoforge 21.1.268 --mc 1.21.1` 装到最后一步炸了：

```
[error] 1 个文件下载失败（共 3890 个），首个：下载失败：
https://piston-data.mojang.com/v1/objects/a7/a76c13...（HTTP Error 404: The specified blob does not exist.）
```

**根因：资源的官方兜底地址从一开始就是错的。**

`install_assets()` 用 `https://piston-data.mojang.com/v1/objects/<ab>/<hash>` 当官方地址，
那是「版本包/元数据」的地址，**从来不提供资源 blob**——所以只要 BMCLAPI 少一个对象，
兜底必然 404，整个安装就退出了。资源对象的正确官方地址是
`https://resources.download.minecraft.net/<ab>/<hash>`（我在这台机器上验过：同一个 hash，
resources 站 200/9101B，piston-data 站 404）。

另外那一个对象（`a76c13da…`）我翻了官方 1.21.1 的索引：**它根本不在里面**。
也就是说你本地 `assets/indexes/17.json` 里混进了一个不存在的 hash（大概率是之前
BMCLAPI 返回过一份过期/不同的索引，被缓存下来了）。

**改了什么**

1. 资源对象地址换成 `resources.download.minecraft.net`，镜像映射同步改成
   `resources.download.minecraft.net/` → `bmclapi2.bangbang93.com/assets/`；
   `piston-data` 那条旧映射保留，只作为历史写法兼容。
2. **索引自愈**：下载失败时把本地 `assets/indexes/<id>.json` 删掉重拉一次，
   只补下失败的那几个名字。缓存里混进鬼 hash 的情况会被这一步修掉。
3. **一个对象缺失不再让整个安装失败**：打印哪个名字、哪个 hash 缺了，然后继续。
   缺一个音效不该拦住启动，游戏里最多是紫黑方块或没声音。
4. 报错信息从「下载失败：<一长串 URL>」改成「下载失败：`minecraft/sounds/...ogg`」，
   直接告诉你是哪个资源，不用拿 hash 去索引里翻。
5. 按 hash 去重：同一个对象被多个名字引用时只下一次（1.21.1 里有 23 个重复）。
6. 新增 `tests/test_assets.py`：去重、坏 hash 丢弃、大小一致才算已有、补下指定的名字。

## v1.14.0 改了什么（资源下载提速）

**先说瓶颈在哪**：1.21 的资源包是 5149 个对象、约 488MB，单个文件平均 90KB，
请求延迟（尤其镜像 302 一跳）远大于传输时间，所以「同时下几个」是唯一有效的旋钮。

**1. 并发从 8 提到 24，而且是连续取活**

以前是固定 8 线程 + `ThreadPoolExecutor` 一批批跑，一个连接卡住 30 秒，另外 7 个线程就干等。
现在是共享队列：谁下完谁接下一个，卡住的那个自己重试，别人照跑。默认 24 并发
（`WMCL_WORKERS=16 wmcl install 1.21.1` 可以改）。

同一批 600 个对象、同一台云主机、同一条代理线路、连续两次实测：

```
固定 8 并发：  238.4 秒   （≈2.5 文件/s，和旧版行为一致：8 线程 + 整批等最慢的那个）
固定 24 并发： 123.0 秒   （≈4.9 文件/s）
```

约 1.9 倍（换更宽的线路波动是 1.9~2.8 倍）。

> v1.17.1 起这条路上又叠了一层连接复用（同一线程一条连接下完整批），
> 同样 24 并发的实测从 3.04 提到 5.94 文件/s，见上面那节。绝对数字难看是因为那台云主机所有流量都走 HTTP 代理，每个请求固定多花 300ms；
你家宽带上单请求几十毫秒，差别会更明显，但「小文件多、延迟主导」这个结构是一样的。

**2. 边下边算 sha1，不再下完再整文件读一遍**

以前 `_stream()` 写完 `part` 后还要 `sha1_of(part)` 把整个文件重读一遍校验，
500MB 资源就是白读 500MB。现在在 `resp.read()` 的循环里就 `h.update(block)`，
写完直接比哈希。老机械盘/小 SSD 上这一项省的时间比看上去多。

**3. 4xx 立刻换源，不再傻重试**

以前同一个地址失败要重试 3 次、每次退避 0.4/0.8/1.2 秒——一个 404 白等 2.4 秒，
镜像里少几个对象就是几分钟。现在 400/401/403/404/410/451 直接跳到下一个候选地址，
只有超时、5xx、429 才退避重试，而且重试挪到整批跑完后的第二轮（只补临时失败）。

**4. 修了一条一直 404 的索引地址**

`bmclapi2.bangbang93.com/assets/indexes/34.json` 是 404，以前每次装都要先撞它、
退避两轮（约 3.6 秒）再回落到官方。现在直接从版本 json 里的官方 URL 走前缀改写，
BMCLAPI 的 `/v1/packages/<hash>/34.json` 是原样镜像的，第一次就成。

**5. 顺手**

- 已存在的文件只比大小（资源对象按内容寻址，大小对上就够），不逐个重算 sha1。
- 任务按大小倒序排，大文件先下，尾巴只剩小文件，收尾快。
- 结束时打印 `资源下载完成：487.9MiB / 172s（2.8MiB/s，峰值并发 24）`，
  库文件同理；卡多久、值不值一眼能看出来。
- `tests/test_download.py`：本地 HTTP 靶场，验证并发真的叠起来、404 只打一次、
  503 会补第二轮、sha1 不符不留残文件、`.part` 续传哈希正确、`workers=1` 真的串行。

## v1.13.0 改了什么（新版 TUI：上下排版、中英双语、一个键建实例）

**1. 用户栏改成上下排**

头像占上面四行（8 列 × 4 行，半块字符 `▀` 上下双色），账号名、正版状态、账号数排在下面，
再往下才是「全局设置」。以前是头像左、信息右，窄屏（24 列）名字一长就挤成一团。

**2. 未登录时用固定紫黑棋盘格，彻底不联网**

以前连没登录的状态都会拿一个固定 uuid 去 `sessionserver.mojang.com` 拉皮肤，没网就停在占位图上，
而且每换一次账号都要等一次网络。现在未登录一律画同一个紫黑 2×2 棋盘（左上/右下深紫 `#1E1626`，
右上/左下浅粉 `#F5D0DC`），**不发任何请求**；只有已登录账号才会在后台线程取官方皮肤，
取不到就退回按 uuid 生成的占位小人，界面不会卡。

**3. 中英双语**（v1.20.0 已删，见顶部）

`settings.json` 新增 `lang`：`auto`（默认，看 `LANG`）/ `zh` / `en`。按 `e` 改完存盘，
回界面立刻换语言。实现是「中文写在代码里 + 一张英文表」（`wmcl/i18n.py`），
漏翻的最坏结果只是那句还是中文，不会崩，也不会冒出一串 `ui.left.title` 这种键名。
英文键更宽（`Source`/`Memory`/`Window` vs 两字中文），左栏和配置栏的键宽都按当前语言算，
不会出现 `SourcBMCLAPI` 这种叠字。

**4. `N` 一个键建实例，`i` / `f` / `n` 合并进来**

以前装原版按 `i`、Fabric 按 `f`、NeoForge 按 `n`、建实例按 `N`，四条路各问各的。
现在只有 `N`（小写 `n` 也行）一个向导：

1. **选游戏版本**：全屏列表，已装的标 `✓` 排最前，后面是 BMCLAPI 的正式版；直接打字就是过滤，
   过滤到一条不剩时 `⏎` 就把你输的当版本 id（离线手输照样能用）；
2. **选加载器**：原版 / Fabric / NeoForge；
3. **选加载器版本**：Fabric 给 loader 列表（stable 有标记），NeoForge 给版本列表，
   `⏎` 用最新；
4. **实例名**：默认 `1.21.1` / `fabric-1.21.1` / `neoforge-21.1.268` 这种，回车就用；
5. 挂起界面跑安装，装完把安装脚本自动建的那个实例改成你起的名字（重名会提示，不留半个目录）。

**5. 顺手**

- 配置栏「内容」恒定显示 `存档 0 模组 0 包 0`，不再只丢一句「（空）」。
- `_wrap()` 按显示宽度折行：中文任意断、`instance.json` 这类英文词整体换行、标点不单独起行。
- 已知边界：**子进程的输出还是中文**（`wmcl install` / `wmcl login` / 体检报告的打印），
  双语目前覆盖 TUI 自己的界面文案。

## v1.12.2 改了什么（修 v1.12 的改名事故）

三个 bug 叠在一起，真机上表现成「改个名，版本跟着改了，游戏起不来，界面还花屏」。

**1. `r` 改名不再把版本写坏**

以前改名只挪目录、只写 `name`。老实例（`instance.json` 里没有 `version`，靠「目录名 == 版本 id」隐式指向）
目录一挪，版本就被解释成新目录名，`versions/<新名>/` 根本不存在 —— 启动直接失败，
配置栏还会显示「原版」，看着像没事。

现在改名**先用旧目录名把有效版本算出来**，再挪目录，最后把 `version` 显式写死进 `instance.json`；
写配置失败会把目录挪回去，不留改了一半的实例。版本目录找不到时，配置栏直接红字
「版本缺失，启动会失败」并给出修法。

已经改坏的实例这样救：

```bash
wmcl instance list                                              # 谁版本不存在一眼能看到
wmcl instance set neoforge26.2 --version neoforge-26.2.0.96     # 填真实版本 id
```

TUI 里也可以按 `E` 直接改 `instance.json` 的 `version`。

**2. 输入框预填改成「选中即替换」**

以前预填是光标停在末尾、敲字往后追加，真机上改个名会拼成 `neoforge-26.2.0.96neoforge-26.2`。
现在预填是**反色选中**状态：敲第一个字整段替换，退格 = 清空，`Ctrl-U` 同理，`⏎` 直接用预填值。

**3. 整行重画，消掉串行残影**

以前差异刷新只补「变了的格子」。汉字占两格，被窄字符覆盖、或长文本改短时，
右半格和尾巴没人擦，屏幕上就留下 `-26.2.0.96`、孤零零一个 `4` 这类碎片，
`类型 原版 jar✗` 也能糊成 `原版 ja-26.2.0.96`。

现在**一行有变化就整行重写**（每格绝对定位，终端把某个字形算成 1 列还是 2 列都不会连累后面的字）。
代价是一帧多写几百字节，老机器来回切选中也感觉不到。

**4. 顺手**

- 内容栏恒定显示 `存档0 模组0 包0`，不再只有一句「（空）」。
- 新增按显示宽度折行的 `_wrap()`：中文任意断，`instance.json` 这类 ASCII 词整体换行，标点不单独起行。

## v1.12.1 改了什么

**「配置」栏不再是几行空值**：选中实例就把它的完整配置摊开，重点是 JVM 参数预览。

- 上半：版本 / 名称 / 类型（原版还是基于哪个 loader、jar 在不在）/ 内存 + 窗口 / Java。
- **JVM 参数预览**：直接把会拼进 `java` 命令行的那串列出来 ——
  `-Xms2048m -Xmx4096m` 后面跟实例+全局合并后的 `jvm_args`，按整词折行，
  不会把 `-XX:+UseG1GC` 劈成两半；没设额外参数时补一句「（只有内存，没设额外参数）」。
- 下面依次是 `env`、`内容`（存档/模组/资源包数量 + 日志时间）、`目录`，
  最后用**最近日志尾巴**把剩余空间填满（按 mtime+size 缓存，不每帧读盘）。
- 配置读坏了也会在栏里写一行「读配置出错：…」，不会再留一块空白。
- 顺带：≥120 列时右栏加宽到 40；窄栏放不下「内存 + 窗口」时自动拆成两行。

## v1.12 改了什么

**TUI 变成主入口**：`wmcl` 裸跑就进界面，三块 btop 式带标题边框，左栏是玩家皮肤的像素头像，
实例除了新建/复制/删除还能改名。

- **`wmcl` 无参数 = TUI**：`subparsers` 不再 `required=True`，裸跑直接进界面；
  真不是 tty（管道、cron）时打一行提示并返回 2，不会卡住。
- **btop 式边框**：三块各自 `╭─ 标题 ───╮ … ╰────╯`，标题嵌在上边框里
  （左上角「用户」「实例」「配置」），中栏右上角带 `1/3` 计数；框内小节用
  ` 全局设置 ╌╌╌╌ ` 这种淡线分隔。
- **皮肤像素头像**：`sessionserver` 查 `textures` → 皮肤 64×64 PNG → **自己解 PNG**
  （zlib + 反滤波，不引 Pillow）→ 取正脸 `(8,8)` 8×8 叠帽子层 `(40,8)` →
  用半块字符 `▀`（前景=上像素、背景=下像素）画成 8 列 × 4 行。
  已登录用账号自己的 uuid，未登录用固定的占位 uuid `e76830b6-fd3a-4cf9-aacb-1a8fe28fe2b8`；
  拉取在**后台线程**里做，慢网不卡界面，取回来才整屏重画；
  结果缓存到 `~/.local/share/wmcl/cache/`，第二次启动完全离线；拿不到就退回按 uuid
  生成的占位小人（灰底 + 发型/眼睛，不是纯色块）。
- **`e` 改全局设置**：`$EDITOR` 打开 `settings.json`，退出编辑器直接回界面（不用回车），
  回来后重新 `load_settings()`，改内存/源/窗口立刻体现在界面上。
- **`r` 实例改名**：目录名和 `instance.json` 的 `name` 一起改，新名字已存在、非法字符、
  空名字都会拒绝且不动文件；`wmcl instance rename <旧> <新>` 是同一个实现。
  原来的「刷新」让给 `Ctrl-R`。
- **复制实例时可以改名**：`C` 的输入框预填 `<原名>-copy`，直接回车用它，也可以当场改。
- **`ansi.rgb()`**：24 位真彩样式（头像每个字符格一对 RGB），终端不支持真彩时
  自动降级成 256 色立方近似；样式按内容去重，不会每帧拼一堆转义串。
- **`wmcl settings show|edit|path`**：不开 TUI 也能看/改全局配置。
- 语法整理：清掉 `tui.py` 里没用到的导入和空变量，重复的栏位参数抽成 `_box/_section/_kv`，
  `prompt()` 支持 Ctrl-U 清空预填内容。

## v1.11.2 改了什么

- **默认窗口 848×480**：`settings.json` 的 `DEFAULTS` 加了 `width` / `height`（848 / 480），
  首次生成的配置文件里直接带着；老的配置文件没有这两个键也会自动取这个默认。
  优先级不变：实例 `instance.json` > 全局 `settings.json` > 848×480。
  右栏「窗口」一行能看到当前生效值。
- **`E` 编辑完直接回界面**：以前 `wmcl instance edit` 退出后还要按一次回车，现在
  编辑器（vim/nano）一退出就重画 TUI。启动/安装/登录这些长任务仍然保留「按 q 回到界面」（单字符，不用敲回车）。
- 版本号 1.11.2。

## v1.11.1 改了什么（重要修正）

**曾内置 rmcl 的 client_id，自建 Azure 应用当时不推荐。**（那个别人的 id 已在 v1.19.0 删除；
v1.19.14 起内置位改为只放你自己的 id，用 `contrib/embed_client_id.py` 注入，见文首。）

v1.10.1 的说法是错的：以为「注册一个 Azure 应用 + 开公共客户端」就能登录。实际上自 2026 年起，
`login_with_xbox` 还要求 client_id 在 Minecraft 的 **AppID 白名单**里，否则即使
OAuth / Xbox Live / XSTS 三步全成功，最后一步也返回：

```
HTTP 403  {"path":"/authentication/login_with_xbox",
           "errorMessage":"Invalid app registration, see https://aka.ms/AppRegInfo"}
```

- 内置 id 改回 `cc1b2d89…`（rmcl 的公开常量，属于已能通过 MC 服务的那类应用）。
  v1.16 起配置里已删掉 `ms_client_id`，直接用它。
- `wmcl login` 遇到这个 403 会直接给中文说明：换内置 id，或去
  [aka.ms/AppRegInfo](https://aka.ms/AppRegInfo) 提交 AppID 申请（审核通过才放行）。
- 错误信息不再吞掉响应体：现在带 `errorMessage` 和 `path`，HTTP 状态也记在异常上，
  不会再只显示一句 `HTTP Error 403: Forbidden`。

## v1.11 改了什么

**首次启动就把全局设置写出来，TUI 里能对实例做复制/删除/改配置。**

- **首次运行生成 `settings.json`**：任何非 `--version` 的命令第一次跑，都会在
  `~/.local/share/wmcl/settings.json` 写一份默认文件
  （`source` / `java_path` / `memory_min` / `memory_max` / `jvm_args` / `env` / `lang` / `theme`），
  并打印一行 `[info] 首次运行，已创建全局设置：…`。身份字段（`username` / `uuid` / `access_token`）
  v1.19.0 起已彻底从 settings 移除，身份只来自 accounts.json 里的微软登录结果。文件已存在就绝不覆盖，坏了也不会被重建。
- **TUI 实例操作**（选中即作用）：
  - `C` 复制实例：存档 / mods / config / 日志 / `instance.json` 整目录拷贝，名字回车自动
    `<原名>-copy`（重复再 `-copy2`），复制后自动选中新实例；超过 1 GB 会先问一句。
  - `D` 删除实例：底栏反色确认 `[y/N]`，显示占用大小并提示「存档一并删除」，默认 N。
  - `E` 编辑配置：挂起界面用 `$EDITOR`（或 `$VISUAL`）打开 `instance.json`，回来整屏重画；
    没设编辑器就提示先 `export EDITOR=vim`。
- **CLI 对称命令**：`wmcl instance clone <源> [新名]`、`wmcl instance rm <实例> [--yes]`；
  `rm` 不带 `--yes` 会打印占用并要你输入 `yes`，非交互环境直接拒绝。
- 键位提示按宽度分三档（≥118 全量 / ≥96 中等 / 更窄精简），100 列也不会把
  「C 复制 D 删除 E 编辑」挤掉。

## v1.10 改了什么

**TUI 重写：自绘 ANSI 转义序列，三栏布局，不再用 curses。**

- 新增 `wmcl/ansi.py`：终端当画布自己画。样式位 + `fg/bg` 按终端能力回落（真彩 → 256 → 16 色），
  宽字符按两列计算，屏幕缓冲按行做差异比较、只重写变化片段；原始模式读键（`termios` + `tty.setraw`），
  方向键 / PgUp/PgDn / Home/End / Delete / Ctrl-C 自己解析，UTF-8 逐字节拼字符。
- `wmcl tui` 改成三栏：**左 账号**（名字、令牌剩余、账号数、全局设置、最近启动）·
  **中 实例**（`▸` 选中 + 反色、`→ 版本`、滚动条、`n/total`）· **右 详情**（版本、类型、jar 有无、
  内存、Java、JVM、env、存档/模组数量、日志时间、目录自动折行）。
- 宽度自适应：≥96 列 28/38、≥80 列 24/32、再窄先砍右栏、<12 列变两栏；窗口 <56×14 直接提示太小。
  运行时改窗口大小会自动重排（每帧查一次 `TIOCGWINSZ`）。
- 键位：`↑↓/jk` 选择、`⏎` 启动、`i/f/n` 装原版/Fabric/NeoForge、`N` 新建实例、`a` 账号（按 1-9 切换）、
  `L` 登录、`d` 体检、`c` 崩溃摘要、`r` 刷新、`q` 退出。
- 启动/安装/登录这类长任务仍然挂起备屏交给 `python3 -m wmcl <子命令>` 跑，结束后回车回到界面（整屏重画）。
- 副产品：Windows 上不再需要 `windows-curses`，`pip install wmcl-launcher` 的 windows extra 可以不要了。
- v1.10.1 补丁：曾把内置 client_id 换成自建的 Azure 应用（`6c9e1c40…`）；v1.19.0 起所有内置 id 均已移除。
  **该做法在 v1.11.1 被撤回**：设备码能出码，但 MC 阶段 403，见上面 v1.11.1 段。

## v1.8 改了什么

**同一个版本可以开多份实例**。实例从「版本 id 的附属」变成独立实体：
`instances/<实例名>/`，目录里 `instance.json` 的 `version` 字段指向版本，游戏目录、
存档、mods、日志各自独立，而 `assets` / `libraries` / client jar 仍然只有全局一份，
第二份实例不会重下任何资源。

- `wmcl instance new 1.21.1` → 自动命名 `1.21.1`，已占用则 `1.21.1-2`、`1.21.1-3`
- `wmcl instance new 1.21.1 生存服` → 指定名字，重名直接报错
- 老数据不带 `version` 字段时按「目录名 == 版本 id」解释，行为与之前完全一致

## v1.7 改了什么

**装完版本就建好实例配置**。`wmcl install / fabric / neoforge` 成功后自动写入
`instances/<版本id>/instance.json`，字段齐全、值全为空（null / `[]` / `{}` / `""`），
含义统一是「沿用全局」，所以生成即无副作用。已存在则不覆盖，老实例照旧。
（v1.16 起改成直接写当时全局的具体值；v1.17 起不再接受 `null`，读到就当没写。）

## v1.6 改了什么

**取消预设命令**。`wmcl preset` 整条移除，`jvm_args` / `env` 只由 `settings.json` 决定：
默认全空，要加什么自己写。程序不替用户选参数，也不提供「一键套用某台机器配置」的入口。

## v1.5 改了什么

1. **新增 `wmcl tui`**：curses 终端界面，左侧实例列表、右侧详情（内存/Java/JVM/env/目录/日志），
   `⏎` 启动、`i/f/n` 装原版/Fabric/NeoForge、`a` 账号、`d` 体检、`c` 崩溃摘要。
   零第三方依赖，Wayland 终端（foot/kitty/alacritty）直接跑。
2. **默认参数清空，面向发布**：`jvm_args` 和 `env` 默认都是 `[]` / `{}`，不再把某台机器的
   Wayland / Crocus 调优强加给所有人；要加什么直接改 settings.json。
3. 体检里的 Wayland 提示改为按会话判断，非 Wayland 环境不再误报黄条。

## v1.4 改了什么

1. **`wmcl doctor`**：启动前体检——内存/可用量 vs Xmx、Java 是否够版本、classpath 有没有缺库、assets index、磁盘剩余、Wayland 环境变量。不联网、不改文件，有阻塞项返回非 0。
2. **`wmcl crash`**：把 `latest.log` / `crash-reports/*.txt` 摘成几行——OOM、缺前置模组、重复模组、Java 版本太新、GLFW 建窗失败等常见原因直接给结论。

## v1.3 改了什么

1. **项目更名**：包 `mcl/` → `wmcl/`，命令 `wmcl`（早期为 `python3 -m wmcl`），窗口标题 Wow! Minecraft Launcher。
2. **MC 令牌缓存**：登录后缓存 Minecraft access_token（24h），留 300 秒余量；期间启动**完全不碰微软接口**。过期才走 `refresh_token → XBL → XSTS → login_with_xbox`。
3. **client_id 必须自备**：`--client-id` > `WMCL_CLIENT_ID` 两级来源，都没有就拒绝登录。
   v1.16 起配置里不再有 `ms_client_id`；v1.19.0 起内置 id 也已删除。
4. **刷新失败降级**：续期时报错但本地令牌还没过期，就用缓存令牌启动，不把整个启动打断。
5. **数据目录自动迁移**：首次运行发现 `~/.local/share/mcl` 且新目录不存在时，直接改名到 `~/.local/share/wmcl`，不用重下 400MB 资源。
6. **账号列表显示缓存状态**：`wmcl accounts` 会打印令牌还剩多久。
7. 未拥有游戏（profile 404）、XSTS 常见错误码都有中文提示。

---

## 1. 为什么这条路能解决 NeoForge 装不上

Prism / RMCL 卡住的链路是：

```
GET https://maven.neoforged.net/api/maven/versions/...   ← 动态 API，被 RST
   ↓ 拿到版本后才会去下载 installer.json / jar
```

BMCLAPI 只镜像 Maven **静态文件**，没有实现这条动态 API 路由，所以配置 maven 镜像也救不了它。

而官方 `neoforge-x.y.z-installer.jar` 内部**自带**这两个文件，实测（本项目已验证）：

```
$ unzip -l neoforge-21.1.1-installer.jar | grep -E "install_profile|version.json"
   install_profile.json        ← 安装规格：libraries / data / processors
   version.json                ← 加载器版本描述（inheritsFrom 1.21.1）
```

所以自己的启动器只需要：**下载 installer.jar（BMCLAPI 有）→ 解包 → 跑 processor**，一次都不碰 `/api/maven/versions`。

实测可用的 BMCLAPI 路径：

| 用途 | 地址 |
|---|---|
| 原版清单 | `/mc/game/version_manifest_v2.json`（302 到官方，自动跟随） |
| 版本 json | `/version/{id}/json` |
| 客户端 jar | `/version/{id}/client` |
| Maven 资源 | `/maven/{group/path}` |
| 资源对象 | `/assets/{hash[:2]}/{hash}` |
| Fabric | `/fabric-meta/v2/versions/loader/{mc}` |
| NeoForge 列表 | `/neoforge/list/{mc}`（仅用于列版本，安装不依赖） |

NeoForge processor 需要的 4 个工具 jar 在 BMCLAPI 上都有（200 实测）：
`installertools`、`jarsplitter`、`AutoRenamingTool:all`、`binarypatcher`，以及 `neoform-*.zip`。

唯一的「非 BMCLAPI」文件是 mojmaps（`client.txt`），来自 `piston-data.mojang.com`，这条在国内通常是通的。

---

## 2. 目录结构

```
wmcl-launcher/
├── wmcl/
│   ├── config.py     # 路径、镜像前缀、settings.json、旧目录迁移
│   ├── net.py        # 下载器：镜像改写 / sha1 / 断点续传 / 并发 / 回退 / 连接复用
│   ├── maven.py      # Maven 坐标 ↔ 本地路径，读 jar 的 Main-Class
│   ├── rules.py      # os/arch/features 规则过滤、inheritsFrom 合并
│   ├── meta.py       # 原版 / Fabric / NeoForge 元数据
│   ├── install.py    # 原版安装：client jar + libraries + assets
│   ├── loaders.py    # Fabric profile；NeoForge installer.jar + processor
│   ├── launch.py     # classpath、natives 解压、参数占位符、进程环境
│   ├── java.py       # JDK 探测 / 自动下载
│   ├── instance.py   # 实例级配置
│   ├── auth.py       # 微软登录 + 令牌缓存
│   ├── doctor.py     # 环境体检
│   ├── crash.py      # 崩溃日志摘要
│   ├── ansi.py        # 自绘 ANSI 屏幕库（无 curses/terminfo，含 24 位色 + 可换调色板）
│   ├── theme.py       # 读 noctalia 渲染出来的调色板，换成界面配色
│   ├── skin.py        # 玩家皮肤 → 头像像素（自解 PNG + 半块字符渲染）
│   ├── tui.py        # 三栏终端界面（建在 ansi.py 上）
│   └── cli.py        # 命令行
├── contrib/noctalia/  # noctalia 模板 + 配置片段（让 noctalia 管 WMCL 配色）
└── README.md
```

数据目录默认 `~/.local/share/wmcl`，可用 `WMCL_HOME` 覆盖（兼容旧的 `MCL_HOME`）：

```
versions/<id>/<id>.json|.jar     libraries/     assets/     runtime/     instances/<id>/
```

旧版 `~/.local/share/mcl` 会在首次运行时自动改名迁移；不想迁移就 `WMCL_NO_MIGRATE=1`。

---

## 3. Java 从哪来（自动供给）

不需要你手动装 JDK。启动/安装时按 **版本 json 的 `javaVersion.majorVersion`** 选，顺序是：

1. `settings.json` 的 `java_path`（写了就用，仅版本偏低时给警告）
2. `runtime/jdk-<major>/bin/java`（以前下载过的）
3. 系统 `JAVA_HOME` / `PATH` 里的 java（**版本必须够**，否则跳过）
4. 都不满足 → 从清华 Adoptium 镜像下载对应大版本 JDK 到 `runtime/jdk-<major>/`

实测：系统只有 Java 11 时跑 `wmcl neoforge 1.21.1 ...`，会自动拉 JDK 21（约 200MB）再继续，不再报 `找不到 Java`。

各版本要求：1.21.1 → 21；26.2 → 25。想复用手动下载的 Temurin：

```json
{ "java_path": "/home/you/.local/jdk/jdk-21.0.13.1+2/bin/java" }
```

---

## 4. 用法

CLI（只需要 Python 3.10+，无第三方依赖）。先把它装成命令，三选一：

```bash
./install.sh                 # 链接到 ~/.local/bin/wmcl（推荐，零安装）
pipx install .               # 或 pipx，独立 venv，升级不污染系统 Python
pip install --user .         # 或 pip，装进用户 site-packages
```

`install.sh` 只是 `ln -sf $PWD/bin/wmcl ~/.local/bin/wmcl`，项目挪位置后重跑一次即可。
`~/.local/bin` 不在 PATH 的话脚本会提醒你加一行。

装好后所有命令都写成 `wmcl`；没装命令时，下面每条都能用 `python3 -m wmcl` 代替：

```bash
wmcl versions --limit 10          # 看可安装原版
wmcl install 1.21.1               # 装原版
wmcl fabric 1.21.1                # 装 Fabric（自动取最新 loader）
wmcl neoforge 1.21.1 21.1.1       # 装 NeoForge（自动跑 processor）
wmcl list                         # 看已安装
wmcl launch neoforge-21.1.1       # 启动

# 实例：同一版本可开多份（存档/mods/参数各自独立，资源不重下）
wmcl instance new 1.21.1                 # 自动命名 1.21.1-2 之类
wmcl instance new 1.21.1 生存服           # 指定名字
wmcl instance list
wmcl instance set 生存服 --name "1.21.1 生存服" --mem 2048:6144 \
        --extra-jvm="-XX:+UseG1GC" --env MESA_DEBUG=1
wmcl instance show 生存服
wmcl instance edit 生存服                 # 用 $EDITOR 直接改
wmcl instance clone 生存服 生存服-测试      # 整目录复制（存档/mods 都带）
wmcl instance rm 生存服-测试 --yes          # 删实例（不带 --yes 会要你输 yes）
wmcl instance rename 生存服 生存服-二       # 改名（目录 + instance.json 一起改）
wmcl launch 生存服

# 全局设置
wmcl                             # 裸跑 = 进 TUI
wmcl settings show               # 打印 settings.json 生效值
wmcl settings edit               # $EDITOR 打开（= TUI 里按 e）
wmcl settings path               # 只打印文件路径

# 体检 / 排错
wmcl doctor                      # 全局体检
wmcl doctor neoforge-21.1.268    # 只体检某个实例
wmcl crash neoforge-21.1.268     # 崩溃后看摘要
wmcl crash --full                # 连原始日志一起打

# 正版登录
# 登录前先准备自己的 client_id（本启动器不自带）
export WMCL_CLIENT_ID=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
wmcl login                        # 设备码流程，走微软官方登录
wmcl accounts                     # 看账号 + 令牌缓存剩余
wmcl switch <账号名>
```

TUI（推荐，终端里就能完成全部操作；`wmcl` 裸跑就是它）：

```bash
wmcl            # 直接进界面
wmcl tui        # 等价的显式写法
```

界面是三块带标题的框：左「用户」/ 中「实例」/ 右「配置」。宽度来自
`settings.json` 的 `columns` 权重（默认 `[1, 2, 2]`），每栏还有最小宽度；
窗口太小先砍右栏、再砍左栏，低于 56×14 提示「窗口太小」：

```
  Wow! Minecraft Launcher                                                  wmcl 1.17.1   07:58:50
╭─ 用户 ──────────╮ ╭─ 实例 ─────────────────────── 2/2 ──╮ ╭─ 配置 ──────────────────────────────╮
│ ▀▀▀▀▀▀▀▀        │ │   neoforge26.2                      │ │ 版本 1.21.1                         │
│ ▀▀▀▀▀▀▀▀        │ │ ▸ 生存服 → 1.21.1                   │ │ 名称 生存服                         │
│ ▀▀▀▀▀▀▀▀        │ │                                     │ │ 类型 原版  jar✓                     │
│ ▀▀▀▀▀▀▀▀        │ │                                     │ │ 内存 1.0–3.0G  窗口 848×480         │
│ Steve           │ │                                     │ │ Java 自动                           │
│ 正版 ✓ 1h59m    │ │                                     │ │  JVM 参数 ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ │
│ 1 号 · a        │ │                                     │ │  -Xms1024m -Xmx3072m                │
│                 │ │                                     │ │  -DMC_DEBUG_ENABLED=true            │
│  全局设置 ╌╌╌╌╌ │ │                                     │ │  -DMC_DEBUG_PREFER_WAYLAND=true     │
│ 源   镜像       │ │                                     │ │                                     │
│ 主题 内置       │ │                                     │ │  env ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ │
│ 布局 1:2:2      │ │                                     │ │  （空，跟全局）                     │
│ Java 自动       │ │                                     │ │                                     │
│ 内存 1.0–3.0G   │ │                                     │ │  内容 ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ │
│ JVM  空         │ │                                     │ │  存档1 模组0 包0                    │
│ env  空         │ │                                     │ │  日志 刚刚                          │
│ 窗口 848×480    │ │                                     │ │                                     │
│                 │ │                                     │ │  目录 ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ │
│  最近启动 ╌╌╌╌╌ │ │                                     │ │  /tmp/wmcl_shot/instances/生存服    │
│ 生存服          │ │                                     │ │                                     │
│ 刚刚            │ │                                     │ │  最近日志 ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ │
│                 │ │                                     │ │  [12:00:00] [Render thread/INFO]: B │
│                 │ │                                     │ │  [12:00:01] [Render thread/INFO]: O │
│                 │ │                                     │ │  [12:00:03] [Render thread/INFO]: L │
│                 │ │                                     │ │                                     │
│                 │ │                                     │ │                                     │
╰─────────────────╯ ╰─────────────────────────────────────╯ ╰─────────────────────────────────────╯
  ↑↓ 选择  ⏎ 启动  l 目录  m 模组  N 新建  C 复制  D 删除  r 改名  e 全局  E 配置  a 账号  L 登录  q 退出
```

英文界面（`settings.json` 里 `lang` 设成 `en`，或 `LANG=en_US.UTF-8` 且 `lang: auto`）：

```
╭─ Users ──────────────────╮ ╭─ Instances ────────────── 1/2 ──╮ ╭─ Config ─────────────────────────╮
│ ▀▀▀▀▀▀▀▀                 │ │ ▸ neoforge-21.1.268            │ │ Version neoforge-21.1.268        │
│ ▀▀▀▀▀▀▀▀                 │ │   生存服 → 1.21.1              │ │ Name    生存服                   │
│ ▀▀▀▀▀▀▀▀                 │ │                                │ │ Type    on 1.21.1  jar✓          │
│ ▀▀▀▀▀▀▀▀                 │ │                                │ │ Memory  1.0–3.0G                 │
│ Offline                  │ │                                │ │ Window  848×480                  │
│ L sign in                │ │                                │ │ Java    Auto                     │
│ 0 acct · a               │ │                                │ │  JVM args ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ │
│                          │ │                                │ │  -Xms1024m -Xmx3072m             │
│  Global ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ │ │                                │ │                                  │
│ Source BMCLAPI           │ │                                │ │  Content ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ │
│ Java   Auto              │ │                                │ │  saves 1 mods 0 packs 0          │
│ Memory 1.0–3.0G          │ │                                │ │  log just now                    │
│ JVM    empty             │ │                                │ │                                  │
│ env    empty             │ │                                │ │  Folder ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ │
│ Window 848×480           │ │                                │ │  ~/.local/share/wmcl/instances/… │
╰──────────────────────────╯ ╰────────────────────────────────╯ ╰──────────────────────────────────╯
  ↑↓ select ⏎ launch l dir m mods N new C copy D delete r rename e global E config a acct L login q quit
```

键位：

| 键 | 作用 |
| --- | --- |
| `↑↓` / `j` `k` · `PgUp/PgDn` · `Home/End` | 选实例（中栏滚动，右栏跟着变） |
| `⏎` | 启动选中实例（挂起界面，游戏退出后按 `q` 回来） |
| `l` | 在实例目录里拉起文件管理器：`$FILE_MANAGER` 优先，没设就 `yazi` > `ranger` > `lf` > `mc` > `xdg-open`；退出后回界面 |
| `m` | 打开模组列表：`j/k` 选，`空格`/`D` 启用↔禁用（`.jar` ↔ `.jar.disabled`），`l` 进 `mods/`，`h` 返回 |
| `h` | 回上一级视图；最外层提示「已经在主界面」 |
| `N`（或 `n`） | 新建实例向导：选游戏版本（列表可过滤，也能直接输 id）→ 选加载器（原版 / Fabric / NeoForge）→ 选加载器版本 → 实例名 → 自动安装并建实例 |
| `C` | 复制选中实例（整目录，含存档/mods），输入框预填 `<原名>-copy`，可当场改名 |
| `D` | 删除选中实例，底栏反色 `[y/N]` 确认，显示占用大小 |
| `r` | 实例改名：改目录名 + `instance.json` 的 `name`，重名会被拒绝 |
| `e` | 用 `$EDITOR` 改**全局** `settings.json`，退出即回界面并重新加载 |
| `E` | 用 `$EDITOR` 改**当前实例**的 `instance.json`，退出直接回界面 |
| — | `instance.json` 的 `java_path` 可写 `~/jdk-25`（目录，自动补 `/bin/java`）或完整路径 |
| `a` | 账号列表，按 `1-9` 直接切换当前账号 |
| `L` | 登录微软账号（设备码流程，挂起界面跑） |
| `d` / `c` | 体检 / 崩溃摘要（全屏滚动，`↑↓` 翻，`q` 回） |
| `Ctrl-R` | 重新读实例列表和全局设置 |
| `q` / `Esc` | 退出 |

输入框里 `⏎` 确认、`Esc` 取消、`⌫` 删字、`Ctrl-U` 清空（预填的名字可以用这个一键重打）。

设置项在 `~/.local/share/wmcl/settings.json`：

```json
{
  "source": "mirror",
  "java_path": "/home/you/.local/jdk/jdk-21/bin/java",
  "memory_min": 1024,
  "memory_max": 3072,
  "width": 848,
  "height": 480,
  "jvm_args": [],
  "env": {},
  "theme": "default",
  "columns": [1, 2, 2],
  "avatar": "auto"
}
```

`columns` 是三栏宽度权重（左:中:右），写 0 隐藏该栏，详见 v1.17 那节。

`avatar` 决定左上角那个玩家脑袋怎么画：`auto`（默认）在终端支持 sixel 时用真像素、否则退回
8 列 × 4 行的半块字符；`blocks` 强制半块字符；`sixel` 强制 sixel。sixel 先把皮肤 8×8 的脸
最近邻放大到 `8 列 × 格宽` × `4 行 × 格高`（8×16 的字体就是 64×64 点），再用 DCS 画在那 8×4
格子上；半块字符始终画在底下当兜底，图发不出去也照样看得见头像。

格子尺寸先读 `TIOCGWINSZ` 里的像素宽高（多数终端填 0），读不到就发 `CSI 16 t` 让终端自己报，
都不给就退回半块字符——宁可少一层像素，也不赌一个错的缩放比例。环境变量可以硬压：
`WMCL_SIXEL=0/1` 直接关掉或强制打开，`WMCL_CELL=8x16` 指定一格多少像素（跳过探测）。

默认 `jvm_args` / `env` 都是空的：启动器不预设任何机器相关参数，也不提供预设命令。

需要额外参数就直接写进 `settings.json`，例如在 niri + Intel 核显（HD4000~HD5500）上：

```json
{
  "jvm_args": ["-DMC_DEBUG_PREFER_WAYLAND=true", "-Dminecraft.forceOpenGL=true"],
  "env": {"SDL_VIDEO_DRIVER": "wayland", "MESA_LOADER_DRIVER_OVERRIDE": "crocus"}
}
```

只想强制 SDL 走 Wayland、不动 Mesa 驱动，就只留 `"SDL_VIDEO_DRIVER": "wayland"` 和
`"-DMC_DEBUG_PREFER_WAYLAND=true"`。改完不用重启，下次启动生效；实例级也可以用
`instances/<实例名>/instance.json` 的 `jvm_args_extra` / `env` 覆盖。

`source: "official"` 时不做镜像改写，用于排查「镜像挂了还是自己写错了」。

---

## 4.1 配色：让 noctalia 管 WMCL（v1.15 起）

分工是这样的：noctalia 负责算色（壁纸取色、社区 palette、自定义 palette 都行），
把它算好的颜色渲染成一个 JSON；WMCL 只读这个 JSON，把自己那六个样式换掉。
WMCL 不去猜 noctalia 内部用什么算法，也不依赖它的 IPC。

**第 1 步，模板放到 noctalia 模板目录**

```bash
mkdir -p ~/.config/noctalia/templates
cp contrib/noctalia/wmcl-palette.json ~/.config/noctalia/templates/
```

模板长这样（`{{ }}` 是 noctalia 的 token 语法；noctalia 用的是 `<* *>` 块，
不是 matugen 的 Tera，两者不能混）：

```json
{
  "title": "{{ colors.primary.default.hex }}",
  "accent": "{{ colors.secondary.default.hex }}",
  "ok": "{{ colors.tertiary.default.hex }}",
  "warn": "{{ colors.tertiary.default.hex | lighten 20 }}",
  "err": "{{ colors.error.default.hex }}",
  "muted": "{{ colors.outline.default.hex }}",
  "label": "{{ colors.on_surface.default.hex }}"
}
```

**第 2 步，让 noctalia 每次算完色都渲染它** —— 加进 noctalia 的配置
（你手写的那份 `.toml`，不是 GUI 保存的 `~/.local/state/noctalia/settings.toml`）：

```toml
[theme.templates.user.wmcl]
input_path = "$XDG_CONFIG_HOME/noctalia/templates/wmcl-palette.json"
output_path = "$XDG_CONFIG_HOME/wmcl/palette.json"
```

**第 3 步，WMCL 里打开**

```bash
wmcl settings edit     # 或 TUI 里按 e
```

```json
"theme": "noctalia"
```

之后换壁纸、换 palette，noctalia 重新渲染 → `~/.config/wmcl/palette.json` 的 mtime 变 →
WMCL 1.5 秒内自己换色（不用重启）。想立刻看到就按 Ctrl-R。左栏「主题」那一行显示
`Noctalia`；读不到文件会显示 `Noctalia !`，配色退回内置，底部提示原因。

**不想走模板也行**：palette 文件本身就能直接喂给 WMCL ——

```json
"theme": "/home/baka943/.config/noctalia/palettes/Catppuccin.json"
```

WMCL 认 noctalia 的 palette 格式（`{"dark": …, "light": …}` + 16 个 `m*` 角色 + `terminal`），
有 `terminal.normal/bright` 就优先用那 16 个 ANSI 色（本来就是给终端调的），没有才从
`mPrimary/mError/mOutline/mOnSurface` 里挑；默认取 `dark`，加 `"theme_mode": "light"` 取亮色。
这种模式下 palette 是你手挑的那份，壁纸取色的结果不在文件里。

**两句实话**：M3 里没有真正的"绿/黄"，所以模板把 `ok` 和 `warn` 都映射到 `tertiary`
（warn 提亮 20% 区分开）。想要真绿真黄，在 noctalia 配置里加两条自定义色，它们会先被
noctalia 按当前 palette 调色，再给模板用：

```toml
[theme.templates.custom_colors]
success = "#22c55e"
warning = "#f59e0b"
```

然后把模板的 `ok` / `warn` 换成 `{{ colors.success.default.hex }}` /
`{{ colors.warning.default.hex }}`。另外 WMCL 只管自己画的字，终端底色/默认前景色还是
你终端模拟器的（noctalia 的终端模板管那个）。

---

## 5. 实例级配置

一个实例 = 一个游戏目录，指向某个版本。安装完成会自动建一份（目录名 = 版本 id），
要同版本再开一份就 `wmcl instance new`：

```
instances/1.21.1/instance.json          # 装 1.21.1 时自动建
instances/1.21.1-2/instance.json        # wmcl instance new 1.21.1
instances/生存服/instance.json           # wmcl instance new 1.21.1 生存服
```

`version` 字段决定用哪套版本文件；`assets`、`libraries`、jar 全在数据根目录下共享，
多开实例只是多一个目录和几百字节 json，不会重复下载。

刚建好的内容是下面这样：值是**建实例那一刻的全局配置**，打开文件就能看到实际在用多少内存。
（v1.15 及更早建的文件里这些键是 `null`，v1.17 起读到就当没写，取值回到全局那份。）

```json
{
  "version": "1.21.1",
  "name": "1.21.1",
  "memory_min": 2048,
  "memory_max": 6144,
  "jvm_args_extra": [],
  "env": {},
  "java_path": "",
  "width": 1280,
  "height": 720,
  "username": "Player"
}
```

改哪个键就只动哪个键。填好的例子：

```json
{
  "version": "1.21.1",
  "name": "1.21.1 模组服",
  "memory_min": 2048,
  "memory_max": 6144,
  "jvm_args_extra": ["-XX:+UseG1GC"],
  "env": {"MESA_DEBUG": "1"},
  "java_path": "",
  "width": 1280,
  "height": 720
}
```

优先级：**实例 `instance.json` > 全局 `settings.json` > 内置默认**。

- `version`：指向 `versions/<version>`，必填
- `memory_* / java_path / width / height / username`：实例有值就覆盖全局
- `jvm_args_extra`：**追加**在全局 `jvm_args` 之后（v1.16 起实例里不再有整体替换的 `jvm_args`）
- 新建实例时这些键直接写成当时全局配置的值，没有 `null`；v1.17 起读到 `null` 或旧的
  `jvm_args` 键就当它没写（等于沿用全局），不再做「null = 继承」的转换
- `version` 必填：缺了就是坏实例，TUI 右栏显示「版本缺失」，不会拿目录名猜
- 只改一个键也只动那个键，其余既有值原样保留，不会顺手重置
- `wmcl instance set <实例> --extra-jvm "-Xss4m -XX:+UseG1GC"` 可以直接写，参数以 `-` 开头
  也不会被 argparse 当成选项（内部折成 `--extra-jvm=…`）
- `env`：按键合并

所以「一个实例跑整合包要 6G，另一个只跑原版给 2G」这种需求，各自写 `memory_max` 就行。

---

## 6. 正版登录（微软 OAuth 设备码）

用 OAuth 2.0 **设备码流程**：不需要本地回调端口、不弹浏览器、纯终端可用，最适合 niri 无 XWayland 的环境。

### client_id 来源

1. `--client-id <id>` 参数（自己注册且通过 AppID 白名单的 Azure 应用）
2. `WMCL_CLIENT_ID` 环境变量（同一件事，只是不写进命令行）

没有第 3 个来源：v1.19.0 之前内置的 rmcl 公开常量已经删掉，因为借用别人的应用 id
属于绕过应用身份，AppID 审核会直接判不合格。

v1.16 起配置里不再有 `ms_client_id`：填了反而会 403，留着只会误导。

> ⚠️ 自己注册 Azure 应用**不能直接登录**。自 2026 年起，MC 的 `login_with_xbox` 还要求
> client_id 在 AppID 白名单里，否则前三步全过、最后一步 403 `Invalid app registration`。
> 要长期用自己的应用，先去 [aka.ms/AppRegInfo](https://aka.ms/AppRegInfo) 提交申请。
>
> 如果只是想登录开玩，直接 `wmcl login` 就行。自己注册的流程（供申请 AppID 参考）：
>
> 1. 打开 [Azure 门户 → Microsoft Entra ID → 应用注册 → 新注册](https://portal.azure.com/#view/Microsoft_AAD_IAM/ActiveDirectoryMenuBlade/~/RegisteredApps)
> 2. 受支持的账户类型：选包含**个人 Microsoft 账户**的那项
> 3. 「身份验证」→ **允许公共客户端流**：设为「是」
> 4. 复制「应用程序(客户端) ID」，登录时用 `wmcl login --client-id <id>` 传进去
>    （白名单没通过之前，这一步同样会 403）
>
> 注意：光注册不配置会报 `AADSTS70002`（"must be marked as 'mobile'"），就是第 3 步没开；
> 账户类型选成「仅此组织目录」则报 `AADSTS700016`。
>
> 顺带一提：老 Live 的公开 ID `00000000402b5328` 在 consumers 租户下会被拒（`AADSTS700016`），别用。

### 登录

```bash
wmcl login
#  1) 浏览器打开：https://www.microsoft.com/link
#  2) 输入代码：  XXXX-XXXX
```

令牌链路：MS OAuth → Xbox Live (`user.auth.xboxlive.com`) → XSTS → `api.minecraftservices.com` → `/minecraft/profile`。

### 令牌缓存

- 登录后存 `access_token` + `expires_at`（约 24h）+ `refresh_token`
- 启动时 `expires_at - now > 300s` 就直接用，**零网络请求**
- 过期才自动续期：refresh_token → 新 MS 令牌 → 重新换 MC 令牌 → 写回
- 续期失败但本地令牌未过期 → 降级用缓存启动

账号存在 `~/.local/share/wmcl/accounts.json`（权限 600），多账号用 `wmcl switch`。

常见 XSTS 报错已经翻译成人话：

| XErr | 含义 |
|---|---|
| 2148916233 | 该账号没建过 Xbox 档案，先去 xbox.com 登录一次 |
| 2148916235 | 地区不受支持 / 网络环境被判定异常 |
| 2148916236/237 | 需要成人验证 |
| 2148916238 | 未成年账号需家庭组成年人授权 |

---

## 7. 实测结果（2026-11-30 ~ 12-02）

在干净的 `WMCL_HOME` 上全流程跑通：

```
wmcl neoforge 1.21.1 21.1.1
  → 原版 1.21.1（client jar + 56 库）
  → NeoForge 运行库 47 个 + 安装器依赖 76 个
  → 6 个 processor 全部成功
      installertools ×3 → 解 mappings / 下 mojmaps / 合并
      jarsplitter      → 拆 slim/extra
      art.Main         → SRG 重命名
      binarypatcher    → 打补丁生成 client jar
  → neoforge-21.1.1-client.jar 落盘
```

启动验证：

```
wmcl launch neoforge-21.1.1
  ModLauncher 11.0.4 starting
  Found mod file "client-1.21.1-...-srg.jar" [production client provider +net.neoforged:neoforge:21.1.1:client]
  Launching target 'forgeclient'
  [Render thread] 建图集 → 进入游戏主循环
```

v1.3 追加验证：内置 client_id 请求设备码返回 `user_code`（900s 有效；该常量 v1.19.0 已删除）；令牌缓存命中时不发任何请求；旧数据目录改名迁移成功。

---

## 8. 已知边界

1. **只做客户端**。服务端安装（`sides: ["server"]`）的 processor 没实现。
2. **Forge（非 NeoForge）没做**。它的 `install_profile` 结构不同，但思路一致。
3. **老版本（≤1.12）** 的 `minecraftArguments` 和 legacy assets（virtual 目录）只做了基本兼容，未实测。
4. **`WMCL_SKIP_ASSETS=1`** 可跳过资源下载，仅调试用；正常游戏必须有 assets。
5. NeoForge 的 jar 用 JDK 21 跑 processor，启动器本身任意 Python 3.10+ 都行。
6. 26.x 在 HD4600 上可能需要 `-Dorg.lwjgl.vulkan.libname=` 之类参数，未实测；1.21.1 稳。

---

## 9. 下一步可以往哪加

- **读取 / 导入 Prism 实例**：解析 `instance.cfg`，把 `libraries`、`assets` 指过去，省一次下载。
- **Modrinth 安装 mod**：`api.modrinth.com/v2/project/{slug}/version` 拿文件，丢进 `instances/<id>/mods`。
- **多实例独立目录**：现在 `instances/<版本id>/` 已隔离，进一步可让每个实例有自己的 `mods/saves`。

---

## 10. 许可证与法律文件

- `LICENSE` — GNU GPL v3.0 or later，覆盖全部源代码。每个 `.py` 文件头都有一行
  `SPDX-License-Identifier: GPL-3.0-or-later`。
- `TRADEMARK.md` — WMCL 的名字、图标、视觉标识**不在** GPL 授权范围内，fork 必须换成自己的品牌。
- `TERMS.md` — 独立第三方声明、用户义务（必须拥有游戏）、无担保条款、变更披露方式。
- `PRIVACY.md` — 本地存了什么（`accounts.json` 0600、缓存、配置）、请求发往哪些域名、
  明确不收集什么（密码 / cookie / 验证码 / 遥测）。

对外填写 OAuth 同意页或 AppID 表单时，这三个 URL 直接指过来：

```
Home page URL          → 仓库首页
Terms of service URL   → .../blob/main/TERMS.md
Privacy statement URL  → .../blob/main/PRIVACY.md
```
