# 模组开发指南

[安装、签名与回退](../Mods/README.md) · [处理任务](#处理任务) · [文档编辑](#文档编辑) · [编辑器外观](#编辑器外观)

先在模组编辑器中新建对应类型，然后用本页示例替换生成的入口脚本。每段 Python 示例都是一份独立入口。要组合多个示例，把注册语句合并进同一个 `register` 函数，避免后面的定义覆盖前面的定义。

| 类型 | 入口 | 注册对象 | 注册结果 |
| --- | --- | --- | --- |
| `.eft` | `format.py` | `register(editor)` | 处理任务与钩子 |
| `.emd` | `editor.py` | `register(md)` | 写作指令、导入、文章信息、预览及事件 |
| `.edc` | `decoration.py` | `register(editor)` | 界面样式属性 |

文件夹后缀确定类型。每个包都需要独立的 `manifest.json` 和全局唯一的 ID。无依赖填写 `"dependencies": "*"`。使用其他模组的任务钩子时必须直接声明依赖，例如 `"dependencies": {"local.reader": ">=1.0"}`。依赖用于验证版本、安排注册顺序和处理连带停用或删除，不会将另一个包的 Python 模块自动导入当前包。

## 运行方式

- Editor 在独立进程里导入模组，调用 `register` 收集功能描述。每次注册须得到相同结果。安装或试运行时不会替你运行每个操作。请用测试项目检查写入、关闭和错误分支。
- 添加模组时只运行本次新增包的注册代码。试运行时只执行明确选中的包。Editor 校验已安装副本并复用其注册记录，包括已禁用的依赖。新包仍需通过全量依赖与钩子校验，依赖未启用时新包也会暂停。没有注册记录的旧版快照在首次增装时会重新注册，之后按新规则处理。
- 注册函数只声明功能，至少声明一项。回调用接收一个 `ctx` 的普通函数。异步函数、生成器和需要额外必填参数的函数无法通过注册。注册与文档回调有 30 秒超时，交互等待用户回答的时间不计入文档回调时限。
- 运行时会重新导入参与本次调用的已安装副本并比对注册结果。避免依赖全局变量跨调用保留状态。跨进程传递的值应能表示成 JSON，文件路径可返回 `pathlib.Path`，传输时会转成字符串。
- 公开接口提供当前操作所需的数据。请勿修改 Editor 本体、程序源码及已安装副本。独立进程不会限制模组对当前用户文件或网络的访问。

## 处理任务

以下 `format.py` 会在「我的站点 → 文章」下增加一个带配置的两步操作。

```python
def register(editor):
    page = editor.category("我的站点").page("文章")
    page.select("后缀", [".md", ".mdx"])
    page.checkbox("包含草稿", False)
    task = page.task("统计文件")
    task.step("收集", collect)
    task.step("汇总", report)


def collect(ctx):
    files = ctx.articles.rglob("*" + ctx.options["后缀"])
    ctx.state["names"] = [
        p.name for p in files if p.is_file()
        and (ctx.options["包含草稿"] or not p.name.startswith("_"))
    ]
    ctx.log("已读取文件名")


def report(ctx):
    ctx.log(f"找到 {len(ctx.state['names'])} 个文件")
```

| 接口 | 用途 |
| --- | --- |
| `editor.category("工具")` | 大类，可直接添加操作，也可用 `.page("文章")` 添加二级页面。同一大类请统一使用一种层级。 |
| `page.add_task("统计", run)` | 单步骤操作。多步骤用 `page.task(...).step(...).step(...)`。回调为普通函数，接收一个上下文参数。 |
| `page.text(name, default)`、`page.directory(name, default)` | 文本或目录选项，默认空字符串。 |
| `page.select(name, values, default)`、`page.checkbox(name, default)` | 下拉或开关选项，默认首项或关闭。页面选项适用于该页面的自定义操作，各操作独立记忆。 |
| `ctx.project`、`ctx.articles` | 项目根目录和设置中的文章目录，均为 `pathlib.Path`。 |
| `ctx.options`、`ctx.state` | 当前操作的配置和本次执行共享的临时字典。 |
| `ctx.log(text)`、`ctx.ask(prompt)` | 向当前步骤输出，或在主窗口等待输入。用 `ctx.log` 输出可见日志。 |
| `ctx.select_folder(prompt)` | 输入项目内的目录，返回路径。留空返回 `None`。 |
| `ctx.write(path, text)` | 将 UTF-8 文本写入项目内，相对路径从项目根开始。遵循备份设置。直接自行写文件绕过这项保护。 |

辅助 Python 文件放在模组内，可使用 `from .helper import run`。读取资源用 `Path(__file__).parent`。打包版只能使用打包时已包含的库及模组自带的兼容代码，不自动安装第三方依赖。

### 原有操作与钩子

`page.native("process")` 复用内置处理引擎和对应配置。支持 `process`、`extract-base64`、`migrate-images`、`data`、`publish`、`svg`、`quotes` 和 `test`。内置操作与自定义表单应放在不同页面。这些引擎仍按原博客的表单、资源和数据格式处理。需要其他格式可用自己的回调。

```python
def register(editor):
    editor.hooks.before("格式化文档/WP/处理文章", announce)


def announce(ctx):
    ctx.log(f"当前规则 {ctx.options['处理规则']}")
```

`before` 和 `after` 分别在目标操作前后运行。`replace` 可覆盖目标实现，保留前后钩子。钩子目标填写完整菜单路径，包含最终操作名。内置操作在 `ctx.options` 中提供「处理规则」「输入父目录」「功能」。上例需要在清单中直接声明 `"dependencies": {"arti.blog": "*"}`。

多个包可以注册同一路径的任务，也可以为同一任务分别提供替换实现。打开「模组管理 → 按功能」可以独立选择任务及其替换者。钩子只作用于本包自己的任务或明确依赖的任务。切换同路径任务后，原提供者专属的钩子会暂停。前置和后置钩子可并存，按管理页中的优先级依次运行。

同一大类下请统一使用直接操作或二级页面。混用层级、引用不存在的目标、缺少直接依赖、同一包重复注册同一路径或重复替换会使本次安装失败。

## 文档编辑

`editor.py` 的回调接收当前文档数据的副本。`ctx.project`、`ctx.articles` 和 `ctx.path` 为项目、文章目录和文档路径。未命名文章使用临时逻辑路径。`ctx.frontmatter` 是字段字典，没有字段时为 `{}`。YAML 日期会转为字符串。`ctx.filename` 默认指文章文件名，处理资源时可能是资源文件名。

### 斜杠指令、模板和按钮

```python
def register(md):
    md.templates.add("ctf", "### {n} {cursor}\n\n#### 题目\n\n#### 答案\n\n#### 过程\n")
    md.commands.add("question", "插入题目", question)
    md.buttons.add("notes.quote", "引用选区", quote)


def question(ctx):
    title = ctx.ask("题目名称")
    if title:
        ctx.insert(f"### {ctx.next_number():02d} {title}\n\n")
        ctx.insert("#### 题目\n\n{cursor}\n\n#### 答案\n")


def quote(ctx):
    if ctx.selection:
        return "\n".join("> " + line for line in ctx.selection.splitlines())
    return "> {cursor}"
```

- 输入 `/ctf` 使用模板，输入 `/question` 执行指令。指令和模板共用名称，注册时省略 `/`。支持 1 至 40 个文字、数字、下划线或连字符，忽略大小写。也可以从正文的「＋ 插入」菜单选择。
- 同名的模组实现可在功能管理页切换。模组指令优先于同名内置指令或个人模板，切回 Editor 默认即可恢复原项。按钮按 ID 区分，ID 支持 1 至 80 个文字、数字、点、下划线或连字符。
- `ctx.body` 提供正文，`ctx.selection` 在按钮回调中提供选中文字，指令回调中为空字符串。`ctx.ask(prompt)` 由 Editor 在主窗口上方询问。回调可返回字符串，或多次调用 `ctx.insert(text)` 并返回 `None`。插入会合并为一次编辑，两种写法不要混用。未插入且返回 `None` 时保留原文。
- `{n}` 会根据光标前最近的带编号三级标题递增，至少保留两位。`ctx.next_number()` 返回对应整数。`{cursor}` 标记插入后的光标位置。模板和指令输出都会展开标记。

### 图片、附件和链接

```python
def register(md):
    md.imports.override("classify", classify)
    md.imports.override("image.directory", picture_dir)
    md.imports.override("image.markup", picture_tag)


def classify(ctx):
    if ctx.file.suffix.lower() == ".svg":
        return "file"
    return ctx.default()


def picture_dir(ctx):
    return ctx.project / "assets" / "images"


def picture_tag(ctx):
    return f'<img src="{ctx.url}" alt="" style="max-width: 80%; height: auto;" />'
```

`ctx.fallback` 提供本次默认值，未选择资源目录时可能是 `None`。返回 `ctx.default()` 或 `None` 会让 Editor 继续默认处理。不同导入环节可分别交给不同模组。普通 Markdown 默认首次分别选择图片和附件目录，使用相对地址。原博客模式沿用文章信息中的 `imageDir`、`downloadDir`。模组返回的目录和本地资源路径必须位于项目内。

| 注册名 | 额外字段 | 返回值 |
| --- | --- | --- |
| `classify` | `file`、`filename`、`mime`、`origin` | `"image"`、`"file"` 或 `"link"` |
| `image.directory`、`file.directory` | `file` | 目标目录，路径相对于项目根或使用项目内绝对路径 |
| `image.name`、`file.name` | `file`、`filename` | 单个文件名，含后缀。图片默认递增编号，附件默认原名 |
| `image.markup`、`file.markup` | `file` 为目标路径，另有 `filename`、`url` | 插入正文的 Markdown 或 HTML |
| `image.resolve`、`file.resolve` | `filename`、`url` | 本地资源的最终路径，解析回调不支持弹窗 |
| `link.markup` | `label`、`url`、`file` | 超链接文本，手动插入链接时 `file` 为 `None` |

`origin` 可为 `drop`、`clipboard` 或 `picker`。剪贴板中的位图直接进入图片处理流程，没有原始文件路径。复用资源面板中已有引用时无需重新分类。自定义资源标记时请使用 Editor 能识别的链接或图片语法，保证地址能定位到同一份文件。Editor 先暂存新资源，在手动保存时再写入。模组自行写入的文件不受这套暂存机制保护。

### 文章信息和文档事件

```python
def register(md):
    md.frontmatter.register("笔记字段", fields)
    md.events.before_save(confirm_empty)


def fields(ctx):
    if ctx.action == "open":
        return ctx.default()
    data = dict(ctx.frontmatter)
    data.setdefault("title", ctx.path.stem)
    return data


def confirm_empty(ctx):
    if ctx.body.strip():
        return True
    return ctx.ask("正文为空，输入 YES 继续保存") == "YES"
```

在项目设置中将「文章信息 · Frontmatter」切换到「模组接管」。`ctx.action` 为 `open` 或 `save`。返回完整字段字典，或用 `ctx.default()`、`None` 沿用已有值。打开时如建议修改字段，Editor 会显示文章信息窗口供确认。字段会按 YAML 处理。普通笔记可保持「自动识别 YAML」，没有头部时不会强制生成，或用「禁用」让全部内容作为正文编辑。

事件通过 `md.events.on_new(fn)`、`on_open(fn)`、`before_save(fn)`、`after_save(fn)`、`before_close(fn)` 注册。`ctx.event` 为事件名，`ctx.body` 为当前正文。保存前和关闭前回调可返回 `False` 阻止操作。保存后回调出错不会撤销已成功的保存。每种事件每个模组最多注册一次，多个模组可按优先级依次处理。

首次保存和另存为时，保存前回调收到选定的目标路径。取消选择文件不会触发保存事件。另存为选择原文件只触发一次保存流程。关闭前检查被拒绝或出错时，用户可选择仅这一次跳过模组检查，仍会询问如何处理未保存的修改。

启用自定义资源路径解析时，保存会保留移除引用后的图片文件，避免误删共享资源。请自行检查后清理。

### 预览

在项目设置中选「模组预览」。`md.markdown.register` 在预览时转换 Markdown，`md.preview.register` 控制最终页面。两个环节可各选一个提供者。预览在后台运行，回调不能调用 `ctx.ask`。

```python
def register(md):
    md.markdown.register("提示标记", transform)
    md.preview.register("本地笔记模板", render)


def transform(ctx):
    return ctx.body.replace("[[注意]]", "**注意**")


def render(ctx):
    return ctx.render_template("preview.html", section="笔记")
```

将下面的 `preview.html` 放在 `editor.py` 同一目录，并在保存后更新模组哈希。

```html
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>{{title}}</title>
</head>
<body>
  <header>{{section}} · {{filename}}</header>
  <article>{{content}}</article>
</body>
</html>
```

转换函数读取 `ctx.body` 或 `ctx.markdown`，返回 Markdown 字符串，或返回 `ctx.default()` 保留原文。转换只影响预览，不会重写源文档。渲染函数还能通过 `ctx.html` 或 `ctx.content` 获取 Editor 生成的正文 HTML。它可返回完整的 HTML 字符串，或调用 `ctx.render_template(name, **values)` 并返回其结果。模板路径必须是当前包内的相对 `.html` 或 `.htm` 文件。

模板至少包含 `{{content}}` 或 `{{markdown}}` 之一。`{{content}}` 用于插入正文 HTML。`{{title}}`、`{{filename}}`、`{{markdown}}`、`{{frontmatter}}`、`{{wordcount}}` 及附加字段以转义文本呈现。CSS、图片、字体等静态资源请放在模板目录内并使用相对路径。模组预览会过滤页面脚本。

只想自定义排版时，也可直接在设置里选择「自定义 HTML」并指定模板，无需创建模组。此方式使用同一组内置变量，示例中的 `{{section}}` 是模组传入的额外字段，直接使用时可改成固定文字。

## 编辑器外观

`decoration.py` 通过 `editor.style.set(name, value)` 声明样式。每个包对同一属性只能声明一次。多个主题可以组合，若都设置了同一属性，可在「模组管理」中指定某一个实现，或让优先级最高的可用主题生效。

```python
def register(editor):
    editor.style.set("window.background", "#101010")
    editor.style.set("button.radius", 7)
    editor.style.set("document.font_size", 16)
    editor.style.set("code.background", "#161616")
    editor.style.set("code.keyword", "#d7adff")
```

颜色必须使用 `#RRGGBB`。当文字与背景太接近时，Editor 会在显示时调整文字明暗，目标对比度为 4.5∶1。调整不会写回模组或个人设置。下表列出完整属性名。

| 区域 | 颜色属性 |
| --- | --- |
| 窗口、面板 | `window.background`、`window.foreground`、`window.muted`、`panel.background` |
| 按钮 | `button.background`、`button.hover`、`button.selected`、`button.border` |
| 正文 | `document.background`、`document.foreground`、`document.caret`、`document.selection` |
| 代码 | `code.background`、`code.foreground`、`code.keyword`、`code.string`、`code.number`、`code.comment`、`code.operator`、`code.function` |
| 目录树和滚动条 | `tree.background`、`tree.foreground`、`scrollbar.background`、`scrollbar.hover` |

`document.font` 和 `code.font` 接受 1 至 80 个可显示字符组成的字体名称。以下属性只接受整数，范围包含端点。

| 属性 | 范围 |
| --- | --- |
| `button.radius` | 0–12 |
| `panel.radius` | 0–16 |
| `flow.radius` | 0–24 |
| `code.radius` | 0–10 |
| `document.font_size` | 8–36 |
| `code.font_size` | 8–24 |
| `document.line_spacing` | 0–30 |
| `document.paragraph_spacing` | 0–60 |
| `document.padding` | 0–120 |

未知属性、越界值和非法颜色会导致注册失败。建议先用模组编辑器「验证并试运行」，再用临时项目检查正文、代码、按钮悬停和禁用状态下的可读性。
