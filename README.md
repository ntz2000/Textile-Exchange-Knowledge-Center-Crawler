# Textile-Exchange-Knowledge-Center-Crawler
一个用于采集和下载 [Textile Exchange Knowledge Center](https://textileexchange.org/knowledge-center/) 公开资料的 Python 工具。  本项目主要面向纺织认证、TC 审核、标准文件整理、认证规则知识库建设等场景。工具会分页扫描 Textile Exchange Knowledge Center，提取公开资料页面中的标题、详情页链接、文件下载链接、文件名、文件类型、标签等元数据，并保存为结构化的 `metadata.csv`。随后可以根据 `metadata.csv` 批量下载标准文件。  本项目适合作为 RAG 知识库、文档问答系统、审核辅助系统、TC 申请材料预审工具的前置资料采集模块。
