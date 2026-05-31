# Textile Exchange Knowledge Center Crawler

一个用于采集和下载 [Textile Exchange Knowledge Center](https://textileexchange.org/knowledge-center/) 公开资料的 Python 工具。

本项目主要面向纺织认证、TC 审核、标准文件整理、认证规则知识库建设等场景。工具会分页扫描 Textile Exchange Knowledge Center，提取公开资料页面中的标题、详情页链接、文件下载链接、文件名、文件类型、标签等元数据，并保存为结构化的 `metadata.csv`。随后可以根据 `metadata.csv` 批量下载标准文件、认证指南、政策文件、模板文件、日志文件等公开资料。

本项目适合作为 RAG 知识库、文档问答系统、审核辅助系统、TC 申请材料预审工具的前置资料采集模块。

---

## 1. 项目用途

Textile Exchange Knowledge Center 中包含大量与纺织行业标准和认证审核相关的公开资料，例如：

- Textile Exchange Standards 相关文件
- GRS / RCS / OCS / RWS / RDS / RMS / RAS / CCS 等标准资料
- Materials Matter Standard 相关资料
- Content Claim Standard 相关资料
- Transaction Certificate 相关资料
- Scope Certificate 相关资料
- Chain of Custody 相关资料
- Certification、Accreditation、Assurance 相关政策文件
- Guidance、Guide、Manual、Procedure、Protocol 等操作指南
- Template、Log、Form 等审核或申请辅助文件
- Banned Entities Log 等认证审核参考资料

本项目的目标是把这些公开网页资料整理成：

1. 结构化元数据表：`metadata.csv`
2. 页面采集日志：`page_log.csv`
3. 本地下载文件目录：`textile_exchange_downloads/`
4. 文件下载日志：`textile_exchange_downloads/download_log.csv`

这样后续可以进一步进行文档解析、向量化、入库、RAG 检索、规则比对或审核 Agent 构建。

---

## 2. 功能特点

### 元数据采集

- 支持分页扫描 Textile Exchange Knowledge Center
- 支持指定起止页码，例如只采集第 21 页到第 50 页
- 支持 headless 无头浏览器模式
- 支持断点续跑，已经采集过的详情页会自动跳过
- 每处理一个详情页就立即追加写入 `metadata.csv`
- 每一页的处理状态会记录到 `page_log.csv`
- 适合长时间运行或夜间运行
- 遇到临时网络错误、限流或超时时，可以等待后继续运行

### 文件下载

- 支持根据 `metadata.csv` 批量下载文件
- 默认下载到项目根目录下的 `textile_exchange_downloads/`
- 支持 `.part` 临时文件机制，避免半截文件被误认为完整文件
- 支持 HTTP Range 断点续传
- 如果服务器不支持 Range，会自动重新下载未完成文件
- 支持已经下载完成的文件自动跳过
- 支持每个文件下载后固定延时
- 支持遇到限流、超时、服务器错误后等待重试
- 支持无限重试，适合夜间自动运行
- 支持下载日志实时写入，方便排查失败文件

---

## 3. 项目结构

```text
.
├── collect_metadata_append.py
├── collect_metadata_append_overnight.py
├── download_files.py
├── metadata.csv
├── page_log.csv
├── textile_exchange_downloads/
│   ├── downloaded_file_1.pdf
│   ├── downloaded_file_2.xlsx
│   ├── downloaded_file_3.docx
│   └── download_log.csv
└── README.md
```

| 文件或目录 | 说明 |
|---|---|
| `collect_metadata_append.py` | 基础版元数据采集脚本 |
| `collect_metadata_append_overnight.py` | 增强版元数据采集脚本，适合长时间运行和断点续跑 |
| `download_files.py` | 稳健版文件下载脚本，支持断点续传、限流等待和失败重试 |
| `metadata.csv` | 采集得到的资料元数据 |
| `page_log.csv` | 每个列表页的采集日志 |
| `textile_exchange_downloads/` | 默认文件下载目录 |
| `textile_exchange_downloads/download_log.csv` | 文件下载日志 |
| `README.md` | 项目说明文档 |

---

## 4. 环境要求

建议使用 Python 3.9 或更高版本。

主要依赖：

- Python 3.9+
- Playwright
- Chromium browser for Playwright
- requests

安装依赖：

```bash
pip install playwright requests
playwright install chromium
```

如果你后续想使用进度条、数据分析或文档解析，也可以按需安装：

```bash
pip install tqdm pandas
```

---

## 5. 快速开始

### 5.1 采集元数据

例如采集第 1 页到第 20 页：

```bash
python collect_metadata_append_overnight.py --start-page 1 --end-page 20 --delay-ms 10000 --headless
```

继续采集第 21 页到第 50 页：

```bash
python collect_metadata_append_overnight.py --start-page 21 --end-page 50 --delay-ms 10000 --headless
```

参数说明：

| 参数 | 说明 |
|---|---|
| `--start-page` | 开始采集的页码 |
| `--end-page` | 结束采集的页码 |
| `--delay-ms` | 每次请求之间的等待时间，单位为毫秒 |
| `--headless` | 使用无头浏览器模式运行 |

如果担心访问过快导致限流，可以适当调大等待时间：

```bash
python collect_metadata_append_overnight.py --start-page 1 --end-page 50 --delay-ms 15000 --headless
```

---

### 5.2 查看元数据采集结果

采集完成后，会生成：

```text
metadata.csv
page_log.csv
```

其中 `metadata.csv` 保存每个资料页面和文件链接的信息。

`page_log.csv` 保存每个列表页的处理状态，方便检查是否有页面失败、漏采或需要重跑。

---

### 5.3 下载文件

默认只下载更可能与认证审核、标准文件、政策文件、指南、模板相关的资料：

```bash
python download_files.py
```

下载所有存在 `file_url` 的文件：

```bash
python download_files.py --all
```

下载前只查看会下载哪些文件，不真正下载：

```bash
python download_files.py --dry-run
```

推荐的稳健下载命令：

```bash
python download_files.py --all --delay 5 --max-retries 0
```

含义：

- `--all`：下载 `metadata.csv` 中所有有文件链接的资料
- `--delay 5`：每个文件下载完成后等待 5 秒
- `--max-retries 0`：遇到临时错误时无限重试
- 默认输出目录：`textile_exchange_downloads/`

---

## 6. 断点续跑与断点续传

### 6.1 元数据采集断点续跑

采集脚本会读取已有的 `metadata.csv`，并根据 `detail_url` 判断资料是否已经采集过。

如果中途断开、网络异常、程序停止或被限流，可以直接重新运行原来的命令：

```bash
python collect_metadata_append_overnight.py --start-page 21 --end-page 50 --delay-ms 10000 --headless
```

已经采集过的详情页会自动跳过，不会重复写入。

---

### 6.2 文件下载断点续传

下载脚本采用 `.part` 临时文件机制。

例如正在下载：

```text
example.pdf
```

未完成时会先保存为：

```text
example.pdf.part
```

只有完整下载成功后，才会重命名为：

```text
example.pdf
```

这样可以避免半截文件被误认为已经下载完成。

如果程序中途停止，下次重新运行：

```bash
python download_files.py --all --delay 5 --max-retries 0
```

脚本会尝试根据 `.part` 文件继续下载。

说明：

- 如果服务器支持 HTTP Range，则会从 `.part` 文件已有字节位置继续下载
- 如果服务器不支持 HTTP Range，则会自动从头重新下载该文件
- 已经完整下载成功的正式文件会自动跳过
- 正在下载但未完成的 `.part` 文件会保留，供下次续传使用

---

## 7. 限流等待与失败重试

下载脚本会把以下情况视为临时错误，并等待后重试：

- `403 Forbidden`
- `408 Request Timeout`
- `425 Too Early`
- `429 Too Many Requests`
- `500 Internal Server Error`
- `502 Bad Gateway`
- `503 Service Unavailable`
- `504 Gateway Timeout`
- `520` - `524` 等 Cloudflare 相关临时错误
- 网络超时
- 连接中断
- 流式下载中断
- 文件未完整下载

默认等待序列为：

```text
1 分钟 → 3 分钟 → 5 分钟 → 10 分钟 → 20 分钟
```

如果后续仍然失败，会继续按照最后一个等待时间重试，也就是每次等待 20 分钟。

如果网站返回 `Retry-After` 响应头，则优先按照服务器指定的时间等待。

推荐夜间运行命令：

```bash
python download_files.py --all --delay 5 --max-retries 0
```

如果你希望限制最多重试 5 次：

```bash
python download_files.py --all --delay 5 --max-retries 5
```

如果你希望自定义等待序列，例如增加 30 分钟等待：

```bash
python download_files.py --all --delay 5 --max-retries 0 --retry-waits-minutes 1,3,5,10,20,30
```

---

## 8. 输出文件说明

### 8.1 metadata.csv

`metadata.csv` 用于保存采集到的资料元数据。

常见字段如下：

| 字段 | 说明 |
|---|---|
| `list_page` | 来源列表页页码 |
| `title` | 资料标题 |
| `detail_url` | 资料详情页链接 |
| `file_url` | 文件下载链接 |
| `file_name_from_url` | 从下载链接中解析出的文件名 |
| `file_ext` | 文件扩展名，例如 `.pdf`、`.docx`、`.xlsx` |
| `tags` | 页面标签 |
| `status` | 当前资料采集状态 |
| `error` | 错误信息 |
| `collected_at` | 采集时间 |

示例：

```csv
list_page,title,detail_url,file_url,file_name_from_url,file_ext,tags,status,error,collected_at
1,TE-TXL-LOG-225 Banned Entities Log,https://textileexchange.org/knowledge-center/documents/banned-entities-log/,https://textileexchange.org/app/uploads/example.pdf,example.pdf,.pdf,Knowledge Center | Standards Documents | All Resources,ok,,2026-06-01 04:15:43
```

---

### 8.2 page_log.csv

`page_log.csv` 用于记录每个列表页的处理状态。

常见字段如下：

| 字段 | 说明 |
|---|---|
| `page_num` | 页码 |
| `list_url` | 列表页链接 |
| `found_count` | 当前页发现的资料数量 |
| `appended_count` | 当前页新增写入数量 |
| `skipped_count` | 当前页跳过的已有数量 |
| `status` | 当前页处理状态 |
| `error` | 错误信息 |
| `started_at` | 开始处理时间 |
| `finished_at` | 结束处理时间 |

示例：

```csv
page_num,list_url,found_count,appended_count,skipped_count,status,error,started_at,finished_at
21,https://textileexchange.org/knowledge-center/?sf_paged=21,12,0,12,ok,,2026-06-01 05:08:26,2026-06-01 05:08:42
22,https://textileexchange.org/knowledge-center/?sf_paged=22,12,6,6,ok,,2026-06-01 05:08:42,2026-06-01 05:10:04
```

---

### 8.3 textile_exchange_downloads/

文件默认下载到：

```text
textile_exchange_downloads/
```

示例：

```text
textile_exchange_downloads/
├── TE-TXL-LOG-225-V2026.4-Banned-Entities-Log.pdf
├── TE-MM-STN-101-V1.0-Materials-Matter-Standard.pdf
├── TE-TXL-GUI-202-Guidance-Document.pdf
└── download_log.csv
```

---

### 8.4 download_log.csv

`download_log.csv` 用于记录每个文件的下载状态。

常见字段如下：

| 字段 | 说明 |
|---|---|
| `time` | 日志写入时间 |
| `title` | 资料标题 |
| `url` | 文件下载链接 |
| `status` | 下载状态，常见为 `ok`、`skip`、`error` |
| `reason` | 下载原因、跳过原因或错误原因 |
| `path` | 本地保存路径 |
| `bytes` | 文件大小 |
| `attempts` | 当前文件尝试下载次数 |

---

## 9. 常用命令

### 采集前 20 页

```bash
python collect_metadata_append_overnight.py --start-page 1 --end-page 20 --delay-ms 10000 --headless
```

### 继续采集 21-50 页

```bash
python collect_metadata_append_overnight.py --start-page 21 --end-page 50 --delay-ms 10000 --headless
```

### 查看将要下载哪些文件

```bash
python download_files.py --dry-run
```

### 下载默认筛选出的认证审核相关文件

```bash
python download_files.py --delay 5 --max-retries 0
```

### 下载全部文件

```bash
python download_files.py --all --delay 5 --max-retries 0
```

### 单独指定输出目录

```bash
python download_files.py --all --output textile_exchange_downloads --delay 5 --max-retries 0
```

### 设置最多重试 5 次

```bash
python download_files.py --all --delay 5 --max-retries 5
```

### 自定义限流等待时间

```bash
python download_files.py --all --delay 5 --max-retries 0 --retry-waits-minutes 1,3,5,10,20,30
```

---

## 10. 推荐工作流

推荐按照下面的流程使用：

```bash
# Step 1: 采集前 20 页元数据
python collect_metadata_append_overnight.py --start-page 1 --end-page 20 --delay-ms 10000 --headless

# Step 2: 继续采集 21-50 页元数据
python collect_metadata_append_overnight.py --start-page 21 --end-page 50 --delay-ms 10000 --headless

# Step 3: 先查看会下载哪些文件
python download_files.py --all --dry-run

# Step 4: 批量下载全部文件
python download_files.py --all --delay 5 --max-retries 0
```

如果中途停止，直接重新执行 Step 4 即可。

---

## 11. 适用场景

本项目适合用于：

- 构建 Textile Exchange 公开资料知识库
- 收集纺织行业标准文件
- 收集认证审核相关资料
- 收集 TC 审核、Scope Certificate、Transaction Certificate 相关公开资料
- 收集 GRS、RCS、OCS、RWS、RDS、RMS、RAS、CCS 等标准相关文件
- 为 RAG / Agent / 文档问答系统准备原始文件
- 为 TC 申请材料预审工具准备外部规则资料
- 将网页资料整理为结构化 CSV
- 对 PDF、DOCX、XLSX、CSV、ZIP 等文件进行后续解析、入库和检索

---

## 12. 注意事项

1. 本项目仅用于采集公开网页中可访问的资料信息。
2. 本项目不会绕过登录、权限控制、付费限制或反爬保护。
3. 请合理设置请求间隔，避免对目标网站造成过高访问压力。
4. 如果遇到限流，可以增大 `--delay` 或使用更长的 `--retry-waits-minutes`。
5. 如果网站页面结构发生变化，可能需要调整页面解析逻辑。
6. 下载和使用资料时，请遵守 Textile Exchange 官方网站的版权、许可和使用条款。
7. 本项目下载的资料版权归原始权利人所有。

---

## 13. Troubleshooting

### 13.1 Playwright 找不到 Chromium

如果运行时报错提示找不到 Chromium，执行：

```bash
playwright install chromium
```

---

### 13.2 页面加载超时

可以增大采集间隔：

```bash
python collect_metadata_append_overnight.py --start-page 1 --end-page 50 --delay-ms 15000 --headless
```

---

### 13.3 中途断了怎么办？

元数据采集中断：

```bash
python collect_metadata_append_overnight.py --start-page 1 --end-page 50 --delay-ms 10000 --headless
```

文件下载中断：

```bash
python download_files.py --all --delay 5 --max-retries 0
```

脚本会跳过已经完成的文件，并尝试继续下载 `.part` 文件。

---

### 13.4 如何检查哪些页面采集失败？

查看：

```text
page_log.csv
```

如果某一页失败，可以单独重跑该页：

```bash
python collect_metadata_append_overnight.py --start-page 35 --end-page 35 --delay-ms 10000 --headless
```

---

### 13.5 如何检查哪些文件下载失败？

查看：

```text
textile_exchange_downloads/download_log.csv
```

其中 `status=error` 的记录表示下载失败。

如果失败原因是临时网络问题或限流，可以重新运行下载命令：

```bash
python download_files.py --all --delay 5 --max-retries 0
```

---

### 13.6 为什么有些资料没有下载链接？

可能原因包括：

- 该页面本身没有直接文件下载链接
- 文件链接由前端动态生成
- 文件是外部跳转链接
- 页面结构发生变化
- 该资料不是文件型资源，而是网页内容型资源

可以根据具体页面调整解析规则。

---

## 14. Roadmap

- [ ] 支持命令行指定元数据输出路径
- [ ] 支持命令行指定页面日志输出路径
- [ ] 支持只采集指定文件类型
- [ ] 支持只下载 PDF 文件
- [ ] 支持根据 tags 进行更精细的文件筛选
- [ ] 支持生成下载统计报告
- [ ] 支持增量更新最新资料
- [ ] 支持将 `metadata.csv` 转换为 JSONL
- [ ] 支持 PDF / DOCX / XLSX 文本抽取
- [ ] 支持直接生成 RAG 知识库入库文件
- [ ] 支持对下载文件进行去重、重命名和分类归档

---

## 15. Repository Name

推荐仓库名：

```text
textile-exchange-knowledge-crawler
```

或者更偏应用场景的名字：

```text
tc-knowledge-base-crawler
```

---

## 16. License

This project is released for learning, research, and knowledge-base construction purposes.

Recommended license: MIT License.

---

## 17. Disclaimer

This project is an independent open-source tool and is not affiliated with, endorsed by, or sponsored by Textile Exchange.

All collected materials belong to their original copyright holders. Please follow the terms of use of the original website and documents.
