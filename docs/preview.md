# 文档预览

在「Editor 设置 → 文章与预览」为当前项目选择预览方式，保存设置。打开任意文档后点击「预览」，再次点击即可结束预览。浏览器阻止自动关窗时，页面会清空并提示可以手动关闭。

| 方式 | 适用场景 |
| --- | --- |
| Editor 默认预览 | 本机渲染普通 Markdown、表格、标题锚点、列表、围栏代码及项目内图片。无需 Node.js 或 Frontmatter。 |
| 自定义 HTML | 使用自己的页面结构、配色、排版和本地资源。 |
| 模组预览 | 用已安装的 `.emd` 处理文章语法并生成页面。 |
| 原博客 Astro 预览 | 使用原博客的文章组件、样式和插件。需要 Node.js 和项目依赖，打开前会询问信任。 |

预览使用内存中的正文和暂存图片。普通 Markdown 图片相对文章所在目录解析，根路径以项目为准。原博客模式使用文章的 `imageDir` 和 `public`。图片无需先按 Ctrl+S 保存。内置渲染器与博客构建器支持的扩展语法可能不同。

## 接入一份 HTML 模板

可以直接选用随附的 [深色预览模板](preview-example.html)，也可以复制它改成自己的样式。这个模板不需要脚本或额外资源。

将下面的内容保存为 UTF-8 编码的 `preview.html`，在「自定义 HTML」里点「选模板…」，再点「检查模板」。检查会读取模板、核对正文占位符，不会执行脚本。存放在项目内的模板可用相对项目根目录的路径。

```html
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>{{title}}</title>
  <style>
    body { margin: 3rem auto; padding: 0 1.5rem; max-width: 48rem;
           background: #151515; color: #e5e5e5; line-height: 1.8 }
    small { color: #aaa }
    img { max-width: 100% }
    pre { overflow: auto }
  </style>
</head>
<body>
  <small>{{filename}} · {{wordcount}} 字</small>
  <article>{{content}}</article>
  <details><summary>文章信息</summary><pre>{{frontmatter}}</pre></details>
</body>
</html>
```

模板至少包含一个 `{{content}}` 或 `{{markdown}}`。把正文占位符放在元素内部，避免放在属性、样式或脚本里。

| 变量 | 内容 |
| --- | --- |
| `{{content}}` | 渲染后的 HTML 正文 |
| `{{markdown}}` | 经过 HTML 转义的正文原文，可放在 `<pre>` 内 |
| `{{title}}` | 文章标题，缺失时使用文件名主干 |
| `{{filename}}` | 含后缀的文件名 |
| `{{wordcount}}` | 与编辑器采用相同规则统计的字数 |
| `{{frontmatter}}` | JSON 格式的文章字段，缺失时为 `{}` |

除 `{{content}}` 外，变量按文本转义后一次替换。正文内出现的同名占位符按原文保留。

模板可引用同目录及下级目录中的样式表、字体和图片。例如使用 `<link rel="stylesheet" href="css/theme.css">`，样式表内的相对路径以该样式表为基准。请把需要的资源随模板一起保存。预览使用仅监听本机的临时服务，为实际引用的资源生成临时地址，不提供项目目录浏览或任意文件下载。

模板脚本默认停用。确实需要时，先勾选「允许模板申请运行脚本」，再在打开预览时确认具体模板。点「否」会继续无脚本预览。允许后，可使用模板内的静态 `<script>` 或引用本地 `.js`、`.mjs` 文件。脚本能读取预览正文，只向可信模板授权。建议使用自包含脚本，预览不提供通用的模块解析、远程依赖或网络请求接口。文章自带脚本、事件属性及模组返回 HTML 中的脚本均移除。

## 模组接入

在 `.emd` 的 `editor.py` 注册一个预览处理函数。在模组目录下放入上面的 `preview.html`，按模组说明更新哈希、安装并选用对应功能。自定义字段可以写入模板，例如 `{{site}}`。

```python
def register(md):
    md.preview.register("我的预览", render=preview)


def preview(ctx):
    return ctx.render_template("preview.html", site="我的笔记")
```

回调也可以直接返回 HTML 字符串，例如 `return "<article>" + ctx.html + "</article>"`。字符串作为完整结果使用，不会再展开模板变量。动态文字请先用 `html.escape` 转义。需要本地样式或字体时，使用 `ctx.render_template`。

若还注册了 `md.markdown.register("语法处理", render=transform)`，预览会先用 `transform(ctx)` 返回的正文渲染 Markdown，再将结果交给预览回调。上下文提供 `ctx.markdown`、`ctx.frontmatter`、`ctx.path` 和 `ctx.filename`。预览回调另有 `ctx.html`。预览可能反复调用这些函数，请避免交互、写文件或其他副作用。模组的 Python 仍拥有当前用户的权限，只安装可信来源的模组。

## 刷新和位置

- 「实时刷新」开启时，Editor 会合并连续编辑并在后台刷新。关闭后可重新打开预览查看当前正文。切换文档时仍会显示新文档。
- 「同步滚动」按相对进度双向联动。两边换行和图片尺寸不同，同一段的位置可能有偏差。
- 「保留预览位置」控制正文刷新后是否沿用滚动进度。关闭后，刷新时从顶部开始。
- 临时断开会保留上次成功的画面。模板或模组渲染失败时，先修正错误，再点「重新渲染」。
