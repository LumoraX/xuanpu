# xuanpu-editor（基于 TipTap / ProseMirror，随平台分发）

个人空间工作台（`/space/files`）使用的所见即所得块级 Markdown 编辑器，仅在用户打开文本/Markdown 文档时按需动态加载。

- 源码与构建脚本：`web/editor/`
- 核心依赖（均为 MIT 许可）：`@tiptap/core`、`@tiptap/starter-kit`、`@tiptap/extension-code-block-lowlight`、`lowlight`、`@tiptap/extension-task-list`、`@tiptap/extension-task-item`、`@tiptap/extension-table`、`@tiptap/extension-highlight`、`@tiptap/extension-link`、`@tiptap/extension-image`、`@tiptap/extension-placeholder`、`@tiptap/extension-typography`、`tiptap-markdown`（底层为 ProseMirror）。
- 能力：原位所见即所得块级编辑、`/` 斜杠块菜单、划词浮动格式工具条、`@` 人物/项目实时联想芯片、左侧块操作柄（`+` 插入 / `⋮` 拖拽重排与落点线 + 块菜单）、表格行列操作浮层、彩色语法高亮代码块与语言切换、交互式待办复选框、Callout 提示框、Frontmatter 原位增改与 Markdown 双向往返。
- 重新构建：`cd web/editor && npm install && npm run build`。
