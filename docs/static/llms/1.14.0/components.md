# Langflow 1.14.x components

Docs version: 1.14.0
Component index version: 1.14.0

Names, inputs, and outputs from the component index shipped with this release.

## agentics

### aMap (`AMapComponent`)

Augment the input dataframe adding new columns defined in the input schema. Rows are processed independently and in parallel using LLMs.

Module: `lfx.components.agentics.amap_component.AMapComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `source` | Input Table | other: DataFrame, Table | yes | no | Input DataFrame to transform. The schema is automatically inferred from column names and types. |
| `schema` | Schema | table: DataFrame, Table | yes | no | Define the structure of data to generate. Specify column names, descriptions, and types. |
| `return_multiple_instances` | As List | bool | no | no | If True, generate multiple instances of the provided schema for each input row concatenating all them. |
| `instructions` | Instructions | str: Message | no | no | Natural language instructions describing how to transform each input row into the output schema. |
| `append_to_input_columns` | Keep Source Columns | bool | no | yes | Keep original input columns in the output. If disabled, only newly generated columns are returned. This is ignored if As List is set to True. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `states` | Output Table | Table |

### aGenerate (`AgenerateComponent`)

Generate mock data for user defined schema. If a dataframe is provided, the component will generate similar rows.

Module: `lfx.components.agentics.agenerate_component.AgenerateComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `schema` | Schema | table: DataFrame, Table | no | no | Define the structure of data to generate. Specify column names, descriptions, and types. Used only when input DataFrame is not provided. |
| `source` | Input Table | other: DataFrame, Table | no | no | Provide example DataFrame to learn from and generate similar data. Only the first 50 rows will be used as examples. |
| `instructions` | Instructions | str: Message | no | yes | Optional natural language instructions to guide the synthetic data generation process. |
| `batch_size` | Number of Rows to Generate | int | no | no | Number of new synthetic rows to generate. When an Input Table is provided, the generated rows are appended to the original data. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `states` | Output Table | Table |

### aReduce (`AreduceComponent`)

Analyze the entire input dataframe at once and generate a new dataframe following the instruction and the required schema

Module: `lfx.components.agentics.areduce_component.AreduceComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `source` | Input Table | other: DataFrame, Table | yes | no | Input DataFrame to aggregate. The schema is automatically inferred from column names and types. |
| `schema` | Schema | table: DataFrame, Table | yes | no | Define the structure of data to generate. Specify column names, descriptions, and types. |
| `return_multiple_instances` | As List | bool | no | no | If True, generate a list of instances of the provided schema. |
| `instructions` | Instructions | str: Message | no | no | Natural language instructions describing how to aggregate the input data into the output schema. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `states` | Output Table | Table |

## crewai

### CrewAI Agent (`CrewAIAgentComponent`)

Represents an agent of CrewAI.

Module: `lfx.components.crewai.crewai.CrewAIAgentComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `role` | Role | str: Message | no | no | The role of the agent. |
| `goal` | Goal | str: Message | no | no | The objective of the agent. |
| `backstory` | Backstory | str: Message | no | no | The backstory of the agent. |
| `tools` | Tools | other: Tool | no | no | Tools at agents disposal |
| `llm` | Language Model | other: LanguageModel | no | no | Language model that will run the agent. |
| `memory` | Memory | bool | no | yes | Whether the agent should have memory or not |
| `verbose` | Verbose | bool | no | yes |  |
| `allow_delegation` | Allow Delegation | bool | no | no | Whether the agent is allowed to delegate tasks to other agents. |
| `allow_code_execution` | Allow Code Execution | bool | no | yes | Whether the agent is allowed to execute code. |
| `kwargs` | kwargs | dict | no | yes | kwargs of agent. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `output` | Agent |  |

### Hierarchical Crew (`HierarchicalCrewComponent`)

Represents a group of agents, defining how they should collaborate and the tasks they should perform.

Module: `lfx.components.crewai.hierarchical_crew.HierarchicalCrewComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `verbose` | Verbose | int | no | yes |  |
| `memory` | Memory | bool | no | yes |  |
| `use_cache` | Cache | bool | no | yes |  |
| `max_rpm` | Max RPM | int | no | yes |  |
| `share_crew` | Share Crew | bool | no | yes |  |
| `function_calling_llm` | Function Calling LLM | other: LanguageModel | no | yes | Turns the ReAct CrewAI agent into a function-calling agent |
| `agents` | Agents | other: Agent | no | no |  |
| `tasks` | Tasks | other: HierarchicalTask | no | no |  |
| `manager_llm` | Manager LLM | other: LanguageModel | no | no |  |
| `manager_agent` | Manager Agent | other: Agent | no | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `output` | Output | Message |

### Hierarchical Task (`HierarchicalTaskComponent`)

Each task must have a description, an expected output and an agent responsible for execution.

Module: `lfx.components.crewai.hierarchical_task.HierarchicalTaskComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `task_description` | Description | str: Message | no | no | Descriptive text detailing task's purpose and execution. |
| `expected_output` | Expected Output | str: Message | no | no | Clear definition of expected task outcome. |
| `tools` | Tools | other: Tool | no | yes | List of tools/resources limited for task execution. Uses the Agent tools by default. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `task_output` | Task | HierarchicalTask |

### Sequential Crew (`SequentialCrewComponent`)

Represents a group of agents with tasks that are executed sequentially.

Module: `lfx.components.crewai.sequential_crew.SequentialCrewComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `verbose` | Verbose | int | no | yes |  |
| `memory` | Memory | bool | no | yes |  |
| `use_cache` | Cache | bool | no | yes |  |
| `max_rpm` | Max RPM | int | no | yes |  |
| `share_crew` | Share Crew | bool | no | yes |  |
| `function_calling_llm` | Function Calling LLM | other: LanguageModel | no | yes | Turns the ReAct CrewAI agent into a function-calling agent |
| `tasks` | Tasks | other: SequentialTask | no | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `output` | Output | Message |

### Sequential Task Agent (`SequentialTaskAgentComponent`)

Creates a CrewAI Task and its associated Agent.

Module: `lfx.components.crewai.sequential_task_agent.SequentialTaskAgentComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `role` | Role | str: Message | no | no | The role of the agent. |
| `goal` | Goal | str: Message | no | no | The objective of the agent. |
| `backstory` | Backstory | str: Message | no | no | The backstory of the agent. |
| `tools` | Tools | other: Tool | no | no | Tools at agent's disposal |
| `llm` | Language Model | other: LanguageModel | no | no | Language model that will run the agent. |
| `memory` | Memory | bool | no | yes | Whether the agent should have memory or not |
| `verbose` | Verbose | bool | no | yes |  |
| `allow_delegation` | Allow Delegation | bool | no | yes | Whether the agent is allowed to delegate tasks to other agents. |
| `allow_code_execution` | Allow Code Execution | bool | no | yes | Whether the agent is allowed to execute code. |
| `agent_kwargs` | Agent kwargs | dict | no | yes | Additional kwargs for the agent. |
| `task_description` | Task Description | str: Message | no | no | Descriptive text detailing task's purpose and execution. |
| `expected_output` | Expected Task Output | str: Message | no | no | Clear definition of expected task outcome. |
| `async_execution` | Async Execution | bool | no | yes | Boolean flag indicating asynchronous task execution. |
| `previous_task` | Previous Task | other: SequentialTask | no | no | The previous task in the sequence (for chaining). |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `task_output` | Sequential Task | SequentialTask |

### Sequential Task (`SequentialTaskComponent`)

Each task must have a description, an expected output and an agent responsible for execution.

Module: `lfx.components.crewai.sequential_task.SequentialTaskComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `task_description` | Description | str: Message | no | no | Descriptive text detailing task's purpose and execution. |
| `expected_output` | Expected Output | str: Message | no | no | Clear definition of expected task outcome. |
| `tools` | Tools | other: Tool | no | yes | List of tools/resources limited for task execution. Uses the Agent tools by default. |
| `agent` | Agent | other: Agent | yes | no | CrewAI Agent that will perform the task |
| `task` | Task | other: SequentialTask | no | no | CrewAI Task that will perform the task |
| `async_execution` | Async Execution | bool | no | yes | Boolean flag indicating asynchronous task execution. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `task_output` | Task | SequentialTask |

## custom_component

### Custom Component (`CustomComponent`)

Use as a template to create your own component.

Module: `lfx.components.custom_component.custom_component.CustomComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input Value | str: Message | no | no | This is a custom component Input |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `output` | Output | JSON |

## data_source

### API Request (`APIRequestComponent`)

Make HTTP requests using URL or cURL commands.

Index name: `APIRequest`

Module: `lfx.components.data_source.api_request.APIRequestComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `url_input` | URL | str: Message | no | no | Enter the URL for the request. |
| `method` | Method | str | no | no | The HTTP method to use. |
| `mode` | Mode | tab | no | no | Enable cURL mode to populate fields from a cURL command. |
| `query_params` | Query Parameters | other: Data, JSON | no | yes | The query parameters to append to the URL. |
| `body` | Body | table: Data, JSON | no | yes | The body to send with the request as a dictionary (for POST, PATCH, PUT). |
| `headers` | Headers | table: Data, JSON | no | yes | The headers to send with the request |
| `timeout` | Timeout | int | no | yes | The timeout to use for the request. |
| `follow_redirects` | Follow Redirects | bool | no | yes | Whether to follow HTTP redirects. WARNING: Enabling redirects may allow SSRF bypass attacks where a public URL redirects to internal resources. Only enable if you trust the target server. See OWASP SSRF Prevention Cheat Sheet for details. |
| `save_to_file` | Save to File | bool | no | yes | Save the API response to a temporary file |
| `include_httpx_metadata` | Include HTTPx Metadata | bool | no | yes | Include properties such as headers, status_code, response_headers, and redirection_history in the output. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | API Response | JSON |

### Load CSV (`CSVToDataComponent`)

Load a CSV file, CSV from a file path, or a valid CSV string and convert it to a list of Data

Index name: `CSVtoData`

Module: `lfx.components.data_source.csv_to_data.CSVToDataComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `csv_file` | CSV File | file | no | no | Upload a CSV file to convert to a list of Data objects |
| `csv_path` | CSV File Path | str: Message | no | no | Provide the path to the CSV file as pure text |
| `csv_string` | CSV String | str: Message | no | no | Paste a CSV string directly to convert to a list of Data objects |
| `text_key` | Text Key | str: Message | no | no | The key to use for the text column. Defaults to 'text'. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data_list` | JSON List | JSON |

### Load JSON (`JSONToDataComponent`)

Convert a JSON file, JSON from a file path, or a JSON string to a Data object or a list of Data objects

Index name: `JSONtoData`

Module: `lfx.components.data_source.json_to_data.JSONToDataComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `json_file` | JSON File | file | no | no | Upload a JSON file to convert to a Data object or list of Data objects |
| `json_path` | JSON File Path | str: Message | no | no | Provide the path to the JSON file as pure text |
| `json_string` | JSON String | str: Message | no | no | Enter a valid JSON string (object or array) to convert to a Data object or list of Data objects |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | JSON | JSON |

### Mock Data (`MockDataGeneratorComponent`)

Generate mock data for testing and development.

Index name: `MockDataGenerator`

Module: `lfx.components.data_source.mock_data.MockDataGeneratorComponent`

#### Inputs

None.

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `dataframe_output` | Result | Table |
| `message_output` | Result | Message |
| `data_output` | Result | JSON |

### News Search (`NewsSearchComponent`)

Searches Google News via RSS. Returns clean article data.

Index name: `NewsSearch`

Module: `lfx.components.data_source.news_search.NewsSearchComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `query` | Search Query | str: Message | yes | no | Search keywords for news articles. |
| `hl` | Language (hl) | str | no | yes | Language code, e.g. en-US, fr, de. Default: en-US. |
| `gl` | Country (gl) | str | no | yes | Country code, e.g. US, FR, DE. Default: US. |
| `ceid` | Country:Language (ceid) | str | no | yes | e.g. US:en, FR:fr. Default: US:en. |
| `topic` | Topic | str | no | yes | One of: WORLD, NATION, BUSINESS, TECHNOLOGY, ENTERTAINMENT, SCIENCE, SPORTS, HEALTH. |
| `location` | Location (Geo) | str | no | yes | City, state, or country for location-based news. Leave blank for keyword search. |
| `timeout` | Timeout | int | no | yes | Timeout for the request in seconds. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `articles` | News Articles | Table |

### RSS Reader (`RSSReaderComponent`)

Fetches and parses an RSS feed.

Index name: `RSSReaderSimple`

Module: `lfx.components.data_source.rss.RSSReaderComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `rss_url` | RSS Feed URL | str: Message | yes | no | URL of the RSS feed to parse. |
| `timeout` | Timeout | int | no | yes | Timeout for the RSS feed request. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `articles` | Articles | Table |

### SQL Database (`SQLComponent`)

Executes SQL queries on SQLAlchemy-compatible databases.

Module: `lfx.components.data_source.sql_executor.SQLComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `database_url` | Database URL | str: Message | yes | no |  |
| `query` | SQL Query | str: Message | yes | no |  |
| `include_columns` | Include Columns | bool | no | yes |  |
| `add_error` | Add Error | bool | no | yes | If True, the error will be added to the result |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `run_sql_query` | Result Table | Table |

### URL (`URLComponent`)

Fetch content from one or more web pages, following links recursively.

Module: `lfx.components.data_source.url.URLComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `urls` | URLs | str: Message | no | no | Enter one or more URLs to crawl recursively, by clicking the '+' button. |
| `max_depth` | Depth | slider | no | no | Controls how many 'clicks' away from the initial page the crawler will go: - depth 1: only the initial page - depth 2: initial page + all pages linked directly from it - depth 3: initial page + direct links + links found on those direct link pages Note: This is about link traversal, not URL path depth. |
| `prevent_outside` | Prevent Outside | bool | no | yes | If enabled, only crawls URLs within the same domain as the root URL. This helps prevent the crawler from going to external websites. |
| `use_async` | Use Async | bool | no | yes | If enabled, uses asynchronous loading which can be significantly faster but might use more system resources. |
| `follow_redirects` | Follow Redirects | bool | no | yes | If enabled, follows HTTP redirects such as http→https or www/non-www normalization, which most sites rely on to serve their content. When SSRF protection is enabled (the default), every redirect hop is re-validated against the same blocked-IP denylist and DNS-pinned before it is fetched, so following redirects cannot be used to reach internal resources. Disable to capture the first response as-is without following redirects. |
| `format` | Output Format | str | no | yes | Output Format. Use 'Text' to extract the text from the HTML, 'Markdown' to parse the HTML into Markdown format, or 'HTML' for the raw HTML content. |
| `timeout` | Timeout | int | no | yes | Timeout for the request in seconds. |
| `headers` | Headers | table: DataFrame, Table | no | yes | The headers to send with the request |
| `filter_text_html` | Filter Text/HTML | bool | no | yes | If enabled, filters out text/css content type from the results. |
| `continue_on_failure` | Continue on Failure | bool | no | yes | If enabled, continues crawling even if some requests fail. |
| `check_response_status` | Check Response Status | bool | no | yes | If enabled, checks the response status of the request. |
| `autoset_encoding` | Autoset Encoding | bool | no | yes | If enabled, automatically sets the encoding of the request. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `page_results` | Extracted Pages | Table |
| `raw_results` | Raw Content | Message |

### Web Search (`WebSearchComponent`)

Search the web, news, or RSS feeds.

Index name: `UnifiedWebSearch`

Module: `lfx.components.data_source.web_search.WebSearchComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `search_mode` | Search Mode | tab | no | no | Choose search mode: Web (DuckDuckGo), News (Google News), or RSS (Feed Reader) |
| `query` | Search Query | str: Message | yes | no | Search keywords for news articles. |
| `hl` | Language (hl) | str | no | yes | Language code, e.g. en-US, fr, de. Default: en-US. |
| `gl` | Country (gl) | str | no | yes | Country code, e.g. US, FR, DE. Default: US. |
| `ceid` | Country:Language (ceid) | str | no | yes | e.g. US:en, FR:fr. Default: US:en. |
| `topic` | Topic | str | no | yes | One of: WORLD, NATION, BUSINESS, TECHNOLOGY, ENTERTAINMENT, SCIENCE, SPORTS, HEALTH. |
| `location` | Location (Geo) | str | no | yes | City, state, or country for location-based news. Leave blank for keyword search. |
| `timeout` | Timeout | int | no | yes | Timeout for the request in seconds. |
| `max_results` | Max Results | int | no | yes | Maximum number of results to return. Set to 0 to return every result. |
| `max_content_length` | Max Content Length | int | no | yes | Maximum number of characters kept from each scraped page or feed field. Set to 0 to keep the full text. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `results` | Results | Table |

## embeddings

### Embedding Similarity (`EmbeddingSimilarityComponent`)

Compute selected form of similarity between two embedding vectors.

Module: `lfx.components.embeddings.similarity.EmbeddingSimilarityComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `embedding_vectors` | Embedding Vectors | other: Data, JSON | yes | no | A list containing exactly two data objects with embedding vectors to compare. |
| `similarity_metric` | Similarity Metric | str | no | no | Select the similarity metric to use. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `similarity_data` | Similarity Data | JSON |

### Text Embedder (`TextEmbedderComponent`)

Generate embeddings for a given message using the specified embedding model.

Module: `lfx.components.embeddings.text_embedder.TextEmbedderComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `embedding_model` | Embedding Model | other: Embeddings | yes | no | The embedding model to use for generating embeddings. |
| `message` | Message | str: Message | yes | no | The message to generate embeddings for. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `embeddings` | Embedding Data | JSON |

## files_and_knowledge

### Directory (`DirectoryComponent`)

Recursively load files from a directory.

Index name: `Directory`

Module: `lfx.components.files_and_knowledge.directory.DirectoryComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `path` | Path | str: Message | no | no | Path to the directory to load files from. Defaults to current directory ('.') |
| `types` | File Types | str | no | no | File types to load. Select one or more types or leave empty to load all supported types. |
| `depth` | Depth | int | no | no | Depth to search for files. |
| `max_concurrency` | Max Concurrency | int | no | yes | Maximum concurrency for loading files. |
| `load_hidden` | Load Hidden | bool | no | yes | If true, hidden files will be loaded. |
| `recursive` | Recursive | bool | no | yes | If true, the search will be recursive. |
| `silent_errors` | Silent Errors | bool | no | yes | If true, errors will not raise an exception. |
| `use_multithreading` | Use Multithreading | bool | no | yes | If true, multithreading will be used. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `dataframe` | Loaded Files | Table |

### Read File (`FileComponent`)

Loads and returns the content from uploaded files.

Index name: `File`

Module: `lfx.components.files_and_knowledge.file.FileComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `storage_location` | Storage Location | sortableList | no | yes | Choose where to read the file from. |
| `path` | Files | file | no | no | Supported file extensions: csv, json, pdf, txt, md, mdx, yaml, yml, xml, html, htm, docx, py, sh, sql, js, ts, tsx, adoc, asciidoc, asc, bmp, dotx, dotm, docm, jpg, jpeg, png, potx, ppsx, pptm, potm, ppsm, pptx, tiff, xls, xlsx, xhtml, webp; optionally bundled in file extensions: zip, tar, tgz, bz2, gz |
| `file_path` | Server File Path | other: Data, JSON, Message | no | yes | Data object with a 'file_path' property pointing to server file or a Message object with a path to the file. Supercedes 'Path' but supports same file types. |
| `separator` | Separator | str | no | yes | Specify the separator to use between multiple outputs in Message format. |
| `silent_errors` | Silent Errors | bool | no | yes | If true, errors will not raise an exception. |
| `delete_server_file_after_processing` | Delete Server File After Processing | bool | no | yes | If true, the Server File Path will be deleted after processing. |
| `ignore_unsupported_extensions` | Ignore Unsupported Extensions | bool | no | yes | If true, files with unsupported extensions will not be processed. |
| `ignore_unspecified_files` | Ignore Unspecified Files | bool | no | yes | If true, Data with no 'file_path' property will be ignored. |
| `text_encoding` | Text Encoding | str | no | yes | Leave blank to detect encoding automatically for standard text parsing, which reports the selected encoding in logs and raw output metadata. For structured CSV output, leaving this blank uses the parser default. If accents or punctuation look incorrect, enter the file's encoding, such as cp1252 or utf-8. The CSV reader uses the selected encoding but does not add it to structured output metadata. Applies to standard text parsing and CSV, not PDF, DOCX, or the Advanced Parser. |
| `advanced_mode` | Advanced Parser | bool | no | no | Enable advanced document processing and export with Docling for PDFs, images, and office documents. Note that advanced document processing can consume significant resources. |
| `pipeline` | Pipeline | str | no | yes | Docling pipeline to use |
| `use_multithreading` | [Deprecated] Use Multithreading | bool | no | yes | Set 'Processing Concurrency' greater than 1 to enable multithreading. |
| `concurrency_multithreading` | Processing Concurrency | int | no | yes | When multiple files are being processed, the number of files to process concurrently. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `message` | Raw Content | Message |

### File System (`FileSystemToolComponent`)

Sandboxed filesystem access for agents.

Index name: `FileSystemTool`

Module: `lfx.components.files_and_knowledge.filesystem.FileSystemToolComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `root_path` | Workspace Sub-path | str | no | no | Sub-folder inside your sandboxed workspace. Leave empty to use the root of the workspace. Resolves under <BASE_DIR>/shared/<sub_path>/ when AUTO_LOGIN=True (single-user / desktop) or under <BASE_DIR>/users/<your-namespace>/<sub_path>/ when AUTO_LOGIN=False (multi-user, per-user isolation). BASE_DIR is operator-controlled via LANGFLOW_FS_TOOL_BASE_DIR. |
| `read_only` | Read Only | bool | no | yes | If true, write and edit operations are disabled. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `metadata` | JSON | Data, JSON |

### Knowledge (`KnowledgeComponent`)

Ingest into or retrieve from a Langflow knowledge base.

Index name: `Knowledge`

Module: `lfx.components.files_and_knowledge.knowledge.KnowledgeComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `knowledge_base` | Knowledge | str | yes | no | Select the knowledge to load data from. |
| `mode` | Mode | tab | no | no | Switch between writing new data into the knowledge base and querying it. |
| `input_df` | Input | other: Message, Data, JSON, DataFrame, Table | yes | no | Table with all original columns (already chunked / processed). Accepts Message, Data, or DataFrame. If Message or Data is provided, it is converted to a DataFrame automatically. |
| `column_config` | Column Configuration | table: DataFrame, Table | yes | no | Configure column behavior for the knowledge base. |
| `chunk_size` | Chunk Size | int | no | yes | Batch size for processing embeddings |
| `api_key` | Embedding Provider API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `allow_duplicates` | Allow Duplicates | bool | no | yes | Allow duplicate rows in the knowledge base |
| `metadata_json` | Metadata | str | no | yes | Optional JSON object of user metadata applied to every chunk produced by this run (e.g. {"tag": "invoice", "year": "2026"}). Same shape as the upload modal Metadata section so chunks browser filters + Knowledge retrieval metadata_filter work uniformly across upload, folder, and flow-driven ingestion. Malformed JSON is ignored with a warning rather than failing the run. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `dataframe_output` | Results | JSON |
| `retrieve_data` | Results | Table |

### Knowledge Base (`KnowledgeBaseComponent`)

Search and retrieve data from knowledge.

Index name: `KnowledgeBase`

Module: `lfx.components.files_and_knowledge.retrieval.KnowledgeBaseComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `knowledge_base` | Knowledge | str | yes | no | Select the knowledge to load data from. |
| `mode` | Mode | tab | no | no | Switch between writing new data into the knowledge base and querying it. |
| `search_query` | Search Query | str: Message | no | no | Optional search query to filter knowledge base data. |
| `top_k` | Top K Results | int | no | yes | Number of top results to return from the knowledge base. |
| `include_metadata` | Include Metadata | bool | no | no | Whether to include all metadata in the output. If false, only content is returned. |
| `include_embeddings` | Include Embeddings | bool | no | yes | Whether to include embeddings in the output. Only applicable if 'Include Metadata' is enabled. |
| `metadata_filter` | Metadata Filter | str: Message | no | yes | Optional JSON object of user-metadata key/value pairs. Only chunks whose source_metadata matches every key are returned (e.g. {"tag": "invoice"} or {"tag": ["invoice", "audit"]} for OR-of-values). Backends without native filtering apply the match client-side after retrieval. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `retrieve_data` | Results | Table |

### Knowledge Ingestion (`KnowledgeIngestionComponent`)

Create or update knowledge in Langflow.

Index name: `KnowledgeIngestion`

Module: `lfx.components.files_and_knowledge.ingestion.KnowledgeIngestionComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `knowledge_base` | Knowledge | str | yes | no | Select the knowledge to load data from. |
| `mode` | Mode | tab | no | no | Switch between writing new data into the knowledge base and querying it. |
| `input_df` | Input | other: Message, Data, JSON, DataFrame, Table | yes | no | Table with all original columns (already chunked / processed). Accepts Message, Data, or DataFrame. If Message or Data is provided, it is converted to a DataFrame automatically. |
| `column_config` | Column Configuration | table: DataFrame, Table | yes | no | Configure column behavior for the knowledge base. |
| `chunk_size` | Chunk Size | int | no | yes | Batch size for processing embeddings |
| `api_key` | Embedding Provider API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `allow_duplicates` | Allow Duplicates | bool | no | yes | Allow duplicate rows in the knowledge base |
| `metadata_json` | Metadata | str | no | yes | Optional JSON object of user metadata applied to every chunk produced by this run (e.g. {"tag": "invoice", "year": "2026"}). Same shape as the upload modal Metadata section so chunks browser filters + Knowledge retrieval metadata_filter work uniformly across upload, folder, and flow-driven ingestion. Malformed JSON is ignored with a warning rather than failing the run. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `dataframe_output` | Results | JSON |

### Memory Base (`MemoryBaseComponent`)

Retrieve long-term memory from a Memory Base attached to this workflow. When 'Filter by Session' is off, queries run across all sessions.

Index name: `MemoryBase`

Module: `lfx.components.files_and_knowledge.memory_retrieval.MemoryBaseComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `memory_base` | Memory Base | str | yes | no | Memory Base whose captured conversation history will be searched. |
| `search_query` | Search Query | str: Message | no | no | Query used for semantic retrieval against the memory base. |
| `top_k` | Top K Results | int | no | yes | Number of top results to return. |
| `include_metadata` | Include Metadata | bool | no | yes | Include chunk metadata (session_id, sender, timestamp, …) on each row. |
| `filter_by_session` | Filter by Session | bool | no | yes | If enabled, only memories from the current session will be retrieved. Disable to allow retrieval across every session ingested into this Memory Base (useful for cross-conversation recall). |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `retrieve_data` | Results | Table |

### Write File (`SaveToFileComponent`)

Save content to a file in the specified format and return its path.

Index name: `SaveToFile`

Module: `lfx.components.files_and_knowledge.save_file.SaveToFileComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `storage_location` | Storage Location | sortableList | no | yes | Choose where to save the file. |
| `input` | File Content | other: Data, JSON, DataFrame, Table, Message | yes | no | The content to save. Accepts a DataFrame, Data, or Message object directly. Can also accept a JSON string (e.g. '[{"col1": "val1"}]') which will be parsed into a DataFrame, or plain text which will be saved as a Message. |
| `file_name` | File Name | str | yes | no | File name without extension (e.g. 'report'). Extension is added automatically. |
| `append_mode` | Append | bool | no | no | Append to file if it exists (only for Local storage with plain text formats). Not supported for cloud storage (AWS/Google Drive). |
| `local_format` | File Format | str | no | no | Select the file format for local storage. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `message` | File Path | Message |

## files_ingestion

### File Content Retriever (`FileContentRetrieverComponent`)

Retrieves the text content of a file given its path. Connect to an agent as a tool so it can read file contents.

Index name: `FileContentRetriever`

Module: `lfx.components.files_ingestion.file_content_retriever.FileContentRetrieverComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `file_data` | File Data | other: Data, DataFrame, Message | no | no | Output from a Read File component. |
| `persistent_dir` | Persistent Directory | str | no | no | Optional directory for persisting file maps across runs. If empty, maps are kept in memory only. |
| `file_path` | File Path | query: Message | no | no | The full file path as a string (e.g., '/path/to/file.csv'). Do not pass search results or other objects. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `content` | File Content | Message |
| `dataframe` | Table | Table |

### File Description Generator (`FileDescriptionGeneratorComponent`)

Runs OpenDsStar docling-based ingestion to generate searchable file descriptions. Connect output to a vector store's Ingest Data input.

Module: `lfx.components.files_ingestion.file_description_generator.FileDescriptionGeneratorComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `file_data` | File Data | other: Data, DataFrame, Message | no | no | Output from a Read File component. |
| `llm` | Language Model | other: LanguageModel | no | no | LLM used to generate file descriptions. |
| `cache_dir` | Cache Directory | str | no | yes | Directory for caching docling analysis and LLM descriptions. |
| `embedding_model` | Embedding Model | str | no | yes | Embedding model name (used only for cache keying, not for actual embedding). |
| `timeout` | Timeout (seconds) | int | no | yes | Maximum time in seconds for the ingestion subprocess. Increase for large file sets. |
| `batch_size` | Batch Size | int | no | yes | Number of files to process in each LLM batch. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `descriptions` | Descriptions | JSON |

### Merge Flows (`MergeFlowsComponent`)

Merges multiple flows into one. Running this triggers all connected upstream flows.

Index name: `MergeFlows`

Module: `lfx.components.files_ingestion.merge_flows.MergeFlowsComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `inputs` | Inputs | other: Data, DataFrame, Message, Tool, JSON, Table | no | no | Connect any upstream component outputs here. All will run when this component executes. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `done` | Done | Message |

## flow_controls

### If-Else (`ConditionalRouterComponent`)

Routes an input message to a corresponding output based on text comparison.

Index name: `ConditionalRouter`

Module: `lfx.components.flow_controls.conditional_router.ConditionalRouterComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_text` | Text Input | str: Message | yes | no | The primary text input for the operation. |
| `operator` | Operator | str | no | no | The operator to apply for comparing the texts. |
| `match_text` | Match Text | str: Message | yes | no | The text input to compare against. |
| `case_sensitive` | Case Sensitive | bool | no | yes | If true, the comparison will be case sensitive. |
| `true_case_message` | Case True | str: Message | no | yes | The message to pass if the condition is True. |
| `false_case_message` | Case False | str: Message | no | yes | The message to pass if the condition is False. |
| `max_iterations` | Max Iterations | int | no | yes | The maximum number of iterations for the conditional router. |
| `default_route` | Default Route | str | no | yes | The default route to take when max iterations are reached. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `true_result` | True | Message |
| `false_result` | False | Message |

### Condition (`DataConditionalRouterComponent`)

Route Data object(s) based on a condition applied to a specified key, including boolean validation.

Index name: `DataConditionalRouter`

Module: `lfx.components.flow_controls.data_conditional_router.DataConditionalRouterComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data_input` | Data Input | other: Data, JSON | no | no | The Data object or list of Data objects to process |
| `key_name` | Key Name | str: Message | no | no | The name of the key in the Data object(s) to check |
| `operator` | Operator | str | no | no | The operator to apply for comparing the values. 'boolean validator' treats the value as a boolean. |
| `compare_value` | Match Text | str: Message | no | no | The value to compare against (not used for boolean validator) |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `true_output` | True Output | JSON |
| `false_output` | False Output | JSON |

### Flow as Tool (`FlowToolComponent`)

Construct a Tool from a function that runs the loaded Flow.

Index name: `FlowTool`

Module: `lfx.components.flow_controls.flow_tool.FlowToolComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `flow_name` | Flow Name | str | no | no | The name of the flow to run. |
| `tool_name` | Name | str | no | no | The name of the tool. |
| `tool_description` | Description | str | no | no | The description of the tool; defaults to the Flow's description. |
| `return_direct` | Return Direct | bool | no | yes | Return the result directly from the Tool. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `api_build_tool` | Tool | Tool |

### Human Input (`HumanInput`)

Pause the flow for a human-in-the-loop (HITL) decision and route on the chosen action.

Module: `lfx.components.flow_controls.human_input.HumanInput`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `prompt` | Input | str: Message | no | no | Content shown to the human for review. |
| `decisions` | User Choices | actionPicker | yes | no | Choices the human can pick; each becomes a branch output. Pick from the list or type a custom one. |
| `enable_fallback` | Enable Fallback | bool | no | yes | Add a 'fallback' output taken when the answer arrives after the timeout window. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `branch_approve` | Approve | Message |
| `branch_reject` | Reject | Message |

### Listen (`ListenComponent`)

A component to listen for a notification.

Index name: `Listen`

Module: `lfx.components.flow_controls.listen.ListenComponent`

Beta: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `context_key` | Context Key | str: Message | yes | no | The key of the context to listen for. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | JSON | JSON |

### Loop (`LoopComponent`)

Iterates through Data or Message objects, processing items individually and aggregating results from loop inputs.

Module: `lfx.components.flow_controls.loop.LoopComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data` | Inputs | other: DataFrame, Table, Data, Message | no | no | Data to iterate over. Accepts DataFrame, Table, Data, or Message. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `item` | Item | Data, JSON |
| `done` | Done | DataFrame, Table |

### Notify (`NotifyComponent`)

A component to generate a notification to Get Notified component.

Index name: `Notify`

Module: `lfx.components.flow_controls.notify.NotifyComponent`

Beta: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `context_key` | Context Key | str | yes | no | The key of the context to store the notification. |
| `input_value` | Input Data | other: Data, JSON, Message, DataFrame, Table | no | no | The data to store. |
| `append` | Append | bool | no | no | If True, the record will be appended to the notification. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `result` | JSON | JSON |

### Pass (`PassMessageComponent`)

Forwards the input message, unchanged.

Index name: `Pass`

Module: `lfx.components.flow_controls.pass_message.PassMessageComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_message` | Input Message | str: Message | yes | no | The message to be passed forward. |
| `ignored_message` | Ignored Message | str: Message | no | yes | A second message to be ignored. Used as a workaround for continuity. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `output_message` | Output Message | Message |

### Run Flow (`RunFlowComponent`)

Executes another flow from within the same project. Can also be used as a tool for agents. **Select a Flow to use the tool mode**

Index name: `RunFlow`

Module: `lfx.components.flow_controls.run_flow.RunFlowComponent`

Beta: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `flow_name_selected` | Flow Name | str | no | no | The name of the flow to run. |
| `session_id` | Session ID | str: Message | no | yes | The session ID to run the flow in. |
| `cache_flow` | Cache Flow | bool | no | yes | Whether to cache the selected flow. |

#### Outputs

None.

### Sub Flow (`SubFlowComponent`)

Generates a Component from a Flow, with all of its inputs, and

Index name: `SubFlow`

Module: `lfx.components.flow_controls.sub_flow.SubFlowComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `flow_name` | Flow Name | str | no | no | The name of the flow to run. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `flow_outputs` | Flow Outputs | JSON |

## input_output

### Chat Input (`ChatInput`)

Get chat inputs from the Playground.

Module: `lfx.components.input_output.chat.ChatInput`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input Text | str | no | no | Message to be passed as input. |
| `should_store_message` | Store Messages | bool | no | yes | Store the message in the history. |
| `sender` | Sender Type | str | no | yes | Type of sender. |
| `sender_name` | Sender Name | str: Message | no | yes | Name of the sender. |
| `session_id` | Session ID | str: Message | no | yes | The session ID of the chat. If empty, the current session ID parameter will be used. |
| `context_id` | Context ID | str: Message | no | yes | The context ID of the chat. Adds an extra layer to the local memory. |
| `files` | Files | file | no | yes | Files to be sent with the message. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `message` | Chat Message | Message |

### Chat Output (`ChatOutput`)

Display a chat message in the Playground.

Module: `lfx.components.input_output.chat_output.ChatOutput`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Inputs | other: Data, JSON, DataFrame, Table, Message | yes | no | Message to be passed as output. |
| `should_store_message` | Store Messages | bool | no | yes | Store the message in the history. |
| `sender` | Sender Type | str | no | yes | Type of sender. |
| `sender_name` | Sender Name | str: Message | no | yes | Name of the sender. |
| `session_id` | Session ID | str: Message | no | yes | The session ID of the chat. If empty, the current session ID parameter will be used. |
| `context_id` | Context ID | str: Message | no | yes | The context ID of the chat. Adds an extra layer to the local memory. |
| `data_template` | Data Template | str: Message | no | yes | Template to convert Data to Text. If left empty, it will be dynamically set to the Data's text key. |
| `clean_data` | Basic Clean Data | bool | no | yes | Whether to clean data before converting to string. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `message` | Output Message | Message |

### Text Input (`TextInputComponent`)

Get user text inputs.

Index name: `TextInput`

Module: `lfx.components.input_output.text.TextInputComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Text | str: Message | no | no | Text to be passed as input. |
| `use_global_variable` | Use Global Variable | bool | no | yes | Enable to select from global variables (shows globe icon). Disables multiline editing. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `text` | Output Text | Message |

### Text Output (`TextOutputComponent`)

Sends text output via API.

Index name: `TextOutput`

Module: `lfx.components.input_output.text_output.TextOutputComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Inputs | str: Message | no | no | Text to be passed as output. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `text` | Output Text | Message |

### Webhook (`WebhookComponent`)

Index name: `Webhook`

Module: `lfx.components.input_output.webhook.WebhookComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data` | Payload | str: Message | no | yes | Receives a payload from external systems via HTTP POST. |
| `curl` | cURL | str | no | yes |  |
| `endpoint` | Endpoint | str | no | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `output_data` | JSON | JSON |

## langchain_utilities

### CSV Agent (`CSVAgentComponent`)

Construct a CSV agent from a CSV and tools.

Index name: `CSVAgent`

Module: `lfx.components.langchain_utilities.csv_agent.CSVAgentComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Text | str: Message | yes | no | Text to be passed as input and extract info from the CSV File. |
| `handle_parsing_errors` | Handle Parse Errors | bool | no | yes | Should the Agent fix errors when reading user input for better processing? |
| `verbose` | Verbose | bool | no | yes | Legacy toggle. The '> Entering new ... chain' / '> Finished chain.' markers it used to print to stdout are now gated on the LANGCHAIN_VERBOSE environment variable (off by default); set LANGCHAIN_VERBOSE=true to emit them. Toggling this input on its own no longer attaches LangChain's stdout handler. Agent steps remain visible in the UI regardless of this setting. |
| `max_iterations` | Max Iterations | int | no | yes | The maximum number of attempts the agent can make to complete its task before it stops. |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider or connect a Language Model component. |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `path` | File Path | file: str, Message | yes | no | A CSV File or File Path. |
| `agent_type` | Agent Type | str | no | yes |  |
| `pandas_kwargs` | Pandas Kwargs | dict | no | yes | Pandas Kwargs to be passed to the agent. |
| `allow_dangerous_code` | Allow Dangerous Code | bool | yes | no | SECURITY WARNING: Enabling this allows the agent to execute arbitrary Python code on the server, which can lead to remote code execution vulnerabilities. Only enable this if you fully trust the input sources and understand the security implications. When disabled, the agent can still analyze CSV data but cannot execute custom Python code. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `response` | Response | Message |
| `agent` | Agent | AgentExecutor |

### Character Text Splitter (`CharacterTextSplitterComponent`)

Split text by number of characters.

Index name: `CharacterTextSplitter`

Module: `lfx.components.langchain_utilities.character.CharacterTextSplitterComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `chunk_size` | Chunk Size | int | no | no | The maximum length of each chunk. |
| `chunk_overlap` | Chunk Overlap | int | no | no | The amount of overlap between chunks. |
| `data_input` | Input | other: Document, Data, JSON | yes | no | The texts to split. |
| `separator` | Separator | str: Message | no | no | The characters to split on. If left empty defaults to "\n\n". |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | JSON | JSON |

### ConversationChain (`ConversationChainComponent`)

Chain to have a conversation and load context from memory.

Index name: `ConversationChain`

Module: `lfx.components.langchain_utilities.conversation.ConversationChainComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | str: Message | yes | no | The input value to pass to the chain. |
| `llm` | Language Model | other: LanguageModel | yes | no |  |
| `memory` | Memory | other: BaseChatMemory | no | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `text` | Text | Message |

### HTML Link Extractor (`HtmlLinkExtractorComponent`)

Extract hyperlinks from HTML content.

Index name: `HtmlLinkExtractor`

Module: `lfx.components.langchain_utilities.html_link_extractor.HtmlLinkExtractorComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `kind` | Kind of edge | str | no | no |  |
| `drop_fragments` | Drop URL fragments | bool | no | no |  |
| `data_input` | Input | other: Document, Data, JSON | yes | no | The texts from which to extract links. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | JSON | JSON |

### JsonAgent (`JsonAgentComponent`)

Construct a json agent from an LLM and tools.

Index name: `JsonAgent`

Module: `lfx.components.langchain_utilities.json_agent.JsonAgentComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | str: Message | no | no | The input provided by the user for the agent to process. |
| `handle_parsing_errors` | Handle Parse Errors | bool | no | yes | Should the Agent fix errors when reading user input for better processing? |
| `verbose` | Verbose | bool | no | yes | Legacy toggle. The '> Entering new ... chain' / '> Finished chain.' markers it used to print to stdout are now gated on the LANGCHAIN_VERBOSE environment variable (off by default); set LANGCHAIN_VERBOSE=true to emit them. Toggling this input on its own no longer attaches LangChain's stdout handler. Agent steps remain visible in the UI regardless of this setting. |
| `max_iterations` | Max Iterations | int | no | yes | The maximum number of attempts the agent can make to complete its task before it stops. |
| `llm` | Language Model | other: LanguageModel | yes | no |  |
| `path` | File Path | file | yes | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `response` | Response | Message |
| `agent` | Agent | AgentExecutor |

### LLMCheckerChain (`LLMCheckerChainComponent`)

Chain for question-answering with self-verification.

Index name: `LLMCheckerChain`

Module: `lfx.components.langchain_utilities.llm_checker.LLMCheckerChainComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | str: Message | yes | no | The input value to pass to the chain. |
| `llm` | Language Model | other: LanguageModel | yes | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `text` | Text | Message |

### LLMMathChain (`LLMMathChainComponent`)

Chain that interprets a prompt and executes python code to do math.

Index name: `LLMMathChain`

Module: `lfx.components.langchain_utilities.llm_math.LLMMathChainComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | str: Message | yes | no | The input value to pass to the chain. |
| `llm` | Language Model | other: LanguageModel | yes | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `text` | Message | Message |

### Prompt Hub (`LangChainHubPromptComponent`)

Prompt Component that uses LangChain Hub prompts

Index name: `LangChain Hub Prompt`

Module: `lfx.components.langchain_utilities.langchain_hub.LangChainHubPromptComponent`

Beta: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `langchain_api_key` | LangChain API Key | str | yes | no | The LangChain API Key to use. |
| `langchain_hub_prompt` | LangChain Hub Prompt | str | yes | no | The LangChain Hub prompt to use, i.e., 'efriis/my-first-prompt' |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `prompt` | Build Prompt | Message |

### Fake Embeddings (`FakeEmbeddingsComponent`)

Generate fake embeddings, useful for initial testing and connecting components.

Index name: `LangChainFakeEmbeddings`

Module: `lfx.components.langchain_utilities.fake_embeddings.FakeEmbeddingsComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `dimensions` | Dimensions | int | no | no | The number of dimensions the resulting output embeddings should have. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `embeddings` | Embedding Model | Embeddings |

### Language Recursive Text Splitter (`LanguageRecursiveTextSplitterComponent`)

Split text into chunks of a specified length based on language.

Index name: `LanguageRecursiveTextSplitter`

Module: `lfx.components.langchain_utilities.language_recursive.LanguageRecursiveTextSplitterComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `chunk_size` | Chunk Size | int | no | no | The maximum length of each chunk. |
| `chunk_overlap` | Chunk Overlap | int | no | no | The amount of overlap between chunks. |
| `data_input` | Input | other: Document, Data, JSON | yes | no | The texts to split. |
| `code_language` | Code Language | str | no | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | JSON | JSON |

### Natural Language Text Splitter (`NaturalLanguageTextSplitterComponent`)

Split text based on natural language boundaries, optimized for a specified language.

Index name: `NaturalLanguageTextSplitter`

Module: `lfx.components.langchain_utilities.natural_language.NaturalLanguageTextSplitterComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `chunk_size` | Chunk Size | int | no | no | The maximum number of characters in each chunk after splitting. |
| `chunk_overlap` | Chunk Overlap | int | no | no | The number of characters that overlap between consecutive chunks. |
| `data_input` | Input | other: Document, Data, JSON | yes | no | The text data to be split. |
| `separator` | Separator | str: Message | no | no | The character(s) to use as a delimiter when splitting text. Defaults to "\n\n" if left empty. |
| `language` | Language | str: Message | no | no | The language of the text. Default is "English". Supports multiple languages for better text boundary recognition. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | JSON | JSON |

### OpenAI Tools Agent (`OpenAIToolsAgentComponent`)

Agent that uses tools via openai-tools.

Index name: `OpenAIToolsAgent`

Module: `lfx.components.langchain_utilities.openai_tools.OpenAIToolsAgentComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `tools` | Tools | other: Tool | no | no | These are the tools that the agent can use to help with tasks. |
| `input_value` | Input | str: Message | no | no | The input provided by the user for the agent to process. |
| `handle_parsing_errors` | Handle Parse Errors | bool | no | yes | Should the Agent fix errors when reading user input for better processing? |
| `verbose` | Verbose | bool | no | yes | Legacy toggle. The '> Entering new ... chain' / '> Finished chain.' markers it used to print to stdout are now gated on the LANGCHAIN_VERBOSE environment variable (off by default); set LANGCHAIN_VERBOSE=true to emit them. Toggling this input on its own no longer attaches LangChain's stdout handler. Agent steps remain visible in the UI regardless of this setting. |
| `max_iterations` | Max Iterations | int | no | yes | The maximum number of attempts the agent can make to complete its task before it stops. |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider or connect a Language Model component. |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `system_prompt` | System Prompt | str: Message | no | no | System prompt for the agent. |
| `user_prompt` | Prompt | str: Message | no | no | This prompt must contain 'input' key. |
| `chat_history` | Chat History | other: Data, JSON | no | yes |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `response` | Response | Message |
| `agent` | Agent | AgentExecutor |

### OpenAPI Agent (`OpenAPIAgentComponent`)

Agent to interact with OpenAPI API.

Index name: `OpenAPIAgent`

Module: `lfx.components.langchain_utilities.openapi.OpenAPIAgentComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | str: Message | no | no | The input provided by the user for the agent to process. |
| `handle_parsing_errors` | Handle Parse Errors | bool | no | yes | Should the Agent fix errors when reading user input for better processing? |
| `verbose` | Verbose | bool | no | yes | Legacy toggle. The '> Entering new ... chain' / '> Finished chain.' markers it used to print to stdout are now gated on the LANGCHAIN_VERBOSE environment variable (off by default); set LANGCHAIN_VERBOSE=true to emit them. Toggling this input on its own no longer attaches LangChain's stdout handler. Agent steps remain visible in the UI regardless of this setting. |
| `max_iterations` | Max Iterations | int | no | yes | The maximum number of attempts the agent can make to complete its task before it stops. |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider or connect a Language Model component. |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `path` | File Path | file | yes | no |  |
| `allow_dangerous_requests` | Allow Dangerous Requests | bool | yes | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `response` | Response | Message |
| `agent` | Agent | AgentExecutor |

### Recursive Character Text Splitter (`RecursiveCharacterTextSplitterComponent`)

Split text trying to keep all related text together.

Index name: `RecursiveCharacterTextSplitter`

Module: `lfx.components.langchain_utilities.recursive_character.RecursiveCharacterTextSplitterComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `chunk_size` | Chunk Size | int | no | no | The maximum length of each chunk. |
| `chunk_overlap` | Chunk Overlap | int | no | no | The amount of overlap between chunks. |
| `data_input` | Input | other: Document, Data, JSON | yes | no | The texts to split. |
| `separators` | Separators | str: Message | no | no | The characters to split on. If left empty defaults to ["\n\n", "\n", " ", ""]. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | JSON | JSON |

### Retrieval QA (`RetrievalQAComponent`)

Chain for question-answering querying sources from a retriever.

Index name: `RetrievalQA`

Module: `lfx.components.langchain_utilities.retrieval_qa.RetrievalQAComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | str: Message | yes | no | The input value to pass to the chain. |
| `chain_type` | Chain Type | str | no | yes | Chain type to use. |
| `llm` | Language Model | other: LanguageModel | yes | no |  |
| `retriever` | Retriever | other: Retriever | yes | no |  |
| `memory` | Memory | other: BaseChatMemory | no | no |  |
| `return_source_documents` | Return Source Documents | bool | no | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `text` | Text | Message |

### Runnable Executor (`RunnableExecComponent`)

Execute a runnable. It will try to guess the input and output keys.

Index name: `RunnableExecutor`

Module: `lfx.components.langchain_utilities.runnable_executor.RunnableExecComponent`

Beta: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | str: Message | yes | no |  |
| `runnable` | Agent Executor | other: Chain, AgentExecutor, Agent, Runnable | yes | no |  |
| `input_key` | Input Key | str: Message | no | yes |  |
| `output_key` | Output Key | str: Message | no | yes |  |
| `use_stream` | Stream | bool | no | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `text` | Message | Message |

### SQLAgent (`SQLAgentComponent`)

Construct an SQL agent from an LLM and tools.

Index name: `SQLAgent`

Module: `lfx.components.langchain_utilities.sql.SQLAgentComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | str: Message | no | no | The input provided by the user for the agent to process. |
| `handle_parsing_errors` | Handle Parse Errors | bool | no | yes | Should the Agent fix errors when reading user input for better processing? |
| `verbose` | Verbose | bool | no | yes | Legacy toggle. The '> Entering new ... chain' / '> Finished chain.' markers it used to print to stdout are now gated on the LANGCHAIN_VERBOSE environment variable (off by default); set LANGCHAIN_VERBOSE=true to emit them. Toggling this input on its own no longer attaches LangChain's stdout handler. Agent steps remain visible in the UI regardless of this setting. |
| `max_iterations` | Max Iterations | int | no | yes | The maximum number of attempts the agent can make to complete its task before it stops. |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider or connect a Language Model component. |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `database_uri` | Database URI | str: Message | yes | no |  |
| `extra_tools` | Extra Tools | other: Tool | no | yes |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `response` | Response | Message |
| `agent` | Agent | AgentExecutor |

### SQLDatabase (`SQLDatabaseComponent`)

SQL Database

Index name: `SQLDatabase`

Module: `lfx.components.langchain_utilities.sql_database.SQLDatabaseComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `uri` | URI | str | yes | no | URI to the database. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `SQLDatabase` | SQLDatabase | SQLDatabase |

### Natural Language to SQL (`SQLGeneratorComponent`)

Generate SQL from natural language.

Index name: `SQLGenerator`

Module: `lfx.components.langchain_utilities.sql_generator.SQLGeneratorComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | str: Message | yes | no | The input value to pass to the chain. |
| `llm` | Language Model | other: LanguageModel | yes | no |  |
| `db` | SQLDatabase | other: SQLDatabase | yes | no |  |
| `top_k` | Top K | int | no | no | The number of results per select statement to return. |
| `prompt` | Prompt | str: Message | no | no | The prompt must contain `{question}`. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `text` | Message | Message |

### Self Query Retriever (`SelfQueryRetrieverComponent`)

Retriever that uses a vector store and an LLM to generate the vector store queries.

Index name: `SelfQueryRetriever`

Module: `lfx.components.langchain_utilities.self_query.SelfQueryRetrieverComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `query` | Query | other: Message | no | no | Query to be passed as input. |
| `vectorstore` | Vector Store | other: VectorStore | no | no | Vector Store to be passed as input. |
| `attribute_infos` | Metadata Field Info | other: Data, JSON | no | no | Metadata Field Info to be passed as input. |
| `document_content_description` | Document Content Description | str: Message | no | no | Document Content Description to be passed as input. |
| `llm` | LLM | other: LanguageModel | no | no | LLM to be passed as input. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `documents` | Retrieved Documents | JSON |

### Semantic Text Splitter (`SemanticTextSplitterComponent`)

Split text into semantically meaningful chunks using semantic similarity.

Index name: `SemanticTextSplitter`

Module: `lfx.components.langchain_utilities.language_semantic.SemanticTextSplitterComponent`

Beta: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data_inputs` | Data Inputs | other: Data, JSON | yes | no | List of Data objects containing text and metadata to split. |
| `embeddings` | Embeddings | other: Embeddings | yes | no | Embeddings model to use for semantic similarity. Required. |
| `breakpoint_threshold_type` | Breakpoint Threshold Type | str | no | no | Method to determine breakpoints. Options: 'percentile', 'standard_deviation', 'interquartile'. Defaults to 'percentile'. |
| `breakpoint_threshold_amount` | Breakpoint Threshold Amount | float | no | no | Numerical amount for the breakpoint threshold. |
| `number_of_chunks` | Number of Chunks | int | no | no | Number of chunks to split the text into. |
| `sentence_split_regex` | Sentence Split Regex | str: Message | no | yes | Regular expression to split sentences. Optional. |
| `buffer_size` | Buffer Size | int | no | yes | Size of the buffer. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `chunks` | Chunks | JSON |

### Tool Calling Agent (`ToolCallingAgentComponent`)

An agent designed to utilize various tools seamlessly within workflows.

Index name: `ToolCallingAgent`

Module: `lfx.components.langchain_utilities.tool_calling.ToolCallingAgentComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `tools` | Tools | other: Tool | no | no | These are the tools that the agent can use to help with tasks. |
| `input_value` | Input | str: Message | no | no | The input provided by the user for the agent to process. |
| `handle_parsing_errors` | Handle Parse Errors | bool | no | yes | Should the Agent fix errors when reading user input for better processing? |
| `verbose` | Verbose | bool | no | yes | Legacy toggle. The '> Entering new ... chain' / '> Finished chain.' markers it used to print to stdout are now gated on the LANGCHAIN_VERBOSE environment variable (off by default); set LANGCHAIN_VERBOSE=true to emit them. Toggling this input on its own no longer attaches LangChain's stdout handler. Agent steps remain visible in the UI regardless of this setting. |
| `max_iterations` | Max Iterations | int | no | yes | The maximum number of attempts the agent can make to complete its task before it stops. |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider or connect a Language Model component. |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `system_prompt` | System Prompt | str: Message | no | no | System prompt to guide the agent's behavior. |
| `chat_history` | Chat Memory | other: Data, JSON | no | yes | This input stores the chat history, allowing the agent to remember previous conversations. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `response` | Response | Message |
| `agent` | Agent | AgentExecutor |

### VectorStoreInfo (`VectorStoreInfoComponent`)

Information about a VectorStore

Index name: `VectorStoreInfo`

Module: `lfx.components.langchain_utilities.vector_store_info.VectorStoreInfoComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `vectorstore_name` | Name | str: Message | yes | no | Name of the VectorStore |
| `vectorstore_description` | Description | str: Message | yes | no | Description of the VectorStore |
| `input_vectorstore` | Vector Store | other: VectorStore | yes | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `info` | Vector Store Info | VectorStoreInfo |

### VectorStoreRouterAgent (`VectorStoreRouterAgentComponent`)

Construct an agent from a Vector Store Router.

Index name: `VectorStoreRouterAgent`

Module: `lfx.components.langchain_utilities.vector_store_router.VectorStoreRouterAgentComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | str: Message | no | no | The input provided by the user for the agent to process. |
| `handle_parsing_errors` | Handle Parse Errors | bool | no | yes | Should the Agent fix errors when reading user input for better processing? |
| `verbose` | Verbose | bool | no | yes | Legacy toggle. The '> Entering new ... chain' / '> Finished chain.' markers it used to print to stdout are now gated on the LANGCHAIN_VERBOSE environment variable (off by default); set LANGCHAIN_VERBOSE=true to emit them. Toggling this input on its own no longer attaches LangChain's stdout handler. Agent steps remain visible in the UI regardless of this setting. |
| `max_iterations` | Max Iterations | int | no | yes | The maximum number of attempts the agent can make to complete its task before it stops. |
| `llm` | Language Model | other: LanguageModel | yes | no |  |
| `vectorstores` | Vector Stores | other: VectorStoreInfo | yes | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `response` | Response | Message |
| `agent` | Agent | AgentExecutor |

### XML Agent (`XMLAgentComponent`)

Agent that uses tools formatting instructions as xml to the Language Model.

Index name: `XMLAgent`

Module: `lfx.components.langchain_utilities.xml_agent.XMLAgentComponent`

Beta: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `tools` | Tools | other: Tool | no | no | These are the tools that the agent can use to help with tasks. |
| `input_value` | Input | str: Message | no | no | The input provided by the user for the agent to process. |
| `handle_parsing_errors` | Handle Parse Errors | bool | no | yes | Should the Agent fix errors when reading user input for better processing? |
| `verbose` | Verbose | bool | no | yes | Legacy toggle. The '> Entering new ... chain' / '> Finished chain.' markers it used to print to stdout are now gated on the LANGCHAIN_VERBOSE environment variable (off by default); set LANGCHAIN_VERBOSE=true to emit them. Toggling this input on its own no longer attaches LangChain's stdout handler. Agent steps remain visible in the UI regardless of this setting. |
| `max_iterations` | Max Iterations | int | no | yes | The maximum number of attempts the agent can make to complete its task before it stops. |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider or connect a Language Model component. |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `chat_history` | Chat History | other: Data, JSON | no | yes |  |
| `system_prompt` | System Prompt | str: Message | no | no | System prompt for the agent. |
| `user_prompt` | Prompt | str: Message | no | no | This prompt must contain 'input' key. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `response` | Response | Message |
| `agent` | Agent | AgentExecutor |

## llm_operations

### Batch Run (`BatchRunComponent`)

Runs an LLM on each row of a DataFrame column. If no column is specified, all columns are used.

Module: `lfx.components.llm_operations.batch_run.BatchRunComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `system_message` | Instructions | str: Message | no | no | Multi-line system instruction for all rows in the DataFrame. |
| `df` | Table | other: DataFrame, Table | yes | no | The DataFrame whose column (specified by 'column_name') we'll treat as text messages. |
| `batch_size` | Batch Size | int | yes | yes | Maximum number of model requests to run at the same time. Rate-limit responses reduce this automatically. |
| `delay_between_batches` | Delay Between Batches (seconds) | float | yes | yes | Optional pause between batches of model requests. |
| `max_rate_limit_retries` | Rate Limit Retries | int | yes | yes | Maximum retries for rate-limited requests. The batch size is reduced after each rate-limit response. |
| `column_name` | Column Name | str: Message | no | no | The name of the DataFrame column to treat as text messages. If empty, each row is sent to the model as TOML text, column names included, which is longer than a single column. |
| `output_column_name` | Output Column Name | str: Message | no | yes | Name of the column where the model's response will be stored. |
| `enable_metadata` | Enable Metadata | bool | no | yes | If True, add metadata to the output DataFrame. input_length counts the characters of each row's text sent to the model, including TOML formatting when Column Name is empty. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `batch_results` | LLM Results | Table |

### Decision Model (`DecisionModelComponent`)

Evaluate a choice, probability, or ordered score

Index name: `DecisionModel`

Module: `lfx.components.llm_operations.decision_model.DecisionModelComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `model` | Decision Model | model | yes | no |  |
| `kind` | Decision Type | str | no | no | Choice picks one option. Boolean answers yes or no. Score places the input on ordered levels. |
| `context` | Context | str: Message | no | no | The text the question is about, such as a message or a document. Required unless a Structured Context is connected. |
| `question` | Question | str: Message | yes | no | What to decide about the Context, such as "Which team should handle this message?" |
| `candidates` | Options | table | no | no | The options to choose between, 2 to 255. ID is a short unique key the result uses, such as refund; Label is the name the model reads. |
| `structured_context` | Structured Context | other: Data, JSON | no | yes | Optional: JSON to judge in place of Context, such as a record from another component. Use Context or Structured Context, not both. |
| `timeout` | Timeout (seconds) | float | no | yes | How long to wait for the decision model: more than 0 and at most 300 seconds. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `result` | Decision Result | JSON |

### Guardrails (Legacy) (`GuardrailsComponent`)

Validates input text against multiple security and safety guardrails using LLM-based detection.

Index name: `GuardrailValidator`

Module: `lfx.components.llm_operations.guardrails.GuardrailsComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `enabled_guardrails` | Guardrails | str | yes | no | Select one or more security guardrails to validate the input against. |
| `input_text` | Input Text | str: Message | yes | no | The text to validate against guardrails. |
| `enable_custom_guardrail` | Enable Custom Guardrail | bool | no | yes | Enable a custom guardrail with your own validation criteria. |
| `custom_guardrail_explanation` | Custom Guardrail Description | str: Message | no | yes | Describe what the custom guardrail should check for. This description will be used by the LLM to validate the input. Be specific and clear about what you want to detect. Examples: 'Detect if the input contains medical terminology or health-related information', 'Check if the text mentions financial transactions or banking details', 'Identify if the content discusses legal matters or contains legal advice'. The LLM will analyze the input text against your custom criteria and return YES if detected, NO otherwise. |
| `heuristic_threshold` | Heuristic Detection Threshold | slider | no | yes | Score threshold (0.0-1.0) for heuristic jailbreak/prompt injection detection. Strong patterns (e.g., 'ignore instructions', 'jailbreak') have high weights, while weak patterns (e.g., 'bypass', 'act as') have low weights. If the cumulative score meets or exceeds this threshold, the input fails immediately. Lower values are more strict; higher values defer more cases to LLM validation. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `pass_result` | Pass | Message |
| `failed_result` | Fail | Message |
| `data_result` | Result Data | Data, JSON |

### Guardrails (`GuardrailsV2Component`)

Check text for unsafe or sensitive content.

Index name: `GuardrailValidatorV2`

Module: `lfx.components.llm_operations.guardrails_v2.GuardrailsV2Component`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_text` | Input Text | str: Message | yes | no | The text to validate. |
| `checking_method` | Checking Method | str | no | no | AI checks preserves the original Guardrails behavior. Rules + AI combines known patterns with one AI check. Rules only checks known patterns and has limited coverage. |
| `enabled_guardrails` | Guardrails | str | yes | no | Checks to run. Connect a model for semantic coverage beyond known rule patterns. |
| `model` | Language Model | model: LanguageModel | yes | no | Select or connect the model used to check your text. Required for either AI checking method. |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your configured key. |
| `enable_custom_guardrail` | Enable Custom Guardrail | bool | no | yes | Add your own AI checking criteria. Requires an AI checking method and a model. |
| `heuristic_threshold` | Strictness | slider | no | yes | Controls known jailbreak and prompt injection checks in AI checks mode. Higher is stricter. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `pass_result` | Pass | Message |
| `failed_result` | Fail | Message |
| `data_result` | Result Data | Data, JSON |

### LLM Selector (`LLMSelectorComponent`)

Routes the input to the most appropriate LLM based on OpenRouter model specifications

Module: `lfx.components.llm_operations.llm_selector.LLMSelectorComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `models` | Language Models | other: LanguageModel | yes | no | List of LLMs to route between |
| `input_value` | Input | str: Message | yes | no | The input message to be routed |
| `judge_llm` | Judge LLM | other: LanguageModel | yes | no | LLM that will evaluate and select the most appropriate model |
| `optimization` | Optimization | str | no | no | Optimization preference for model selection |
| `use_openrouter_specs` | Use OpenRouter Specs | bool | no | yes | Fetch model specifications from OpenRouter API for enhanced routing decisions. If false, only model names will be used. |
| `timeout` | API Timeout | int | no | yes | Timeout for API requests in seconds |
| `fallback_to_first` | Fallback to First Model | bool | no | yes | Use first model as fallback when routing fails |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `output` | Output | Message |
| `selected_model_info` | Selected Model Info | Data, JSON |
| `routing_decision` | Routing Decision | Message |

### Smart Transform (`LambdaFilterComponent`)

Uses an LLM to generate a function for filtering or transforming structured data and messages.

Index name: `Smart Transform`

Module: `lfx.components.llm_operations.lambda_filter.LambdaFilterComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data` | JSON | other: Data, JSON, DataFrame, Table, Message | yes | no | The structured data or text messages to filter or transform using a lambda function. |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `filter_instruction` | Instructions | str: Message | yes | no | Natural language instructions for how to filter or transform the data using a lambda function. Examples: 'Filter the data to only include items where status is active', 'Convert the text to uppercase', 'Keep only first 100 characters' |
| `sample_size` | Sample Size | int | no | yes | For large datasets, number of items to sample from head/tail. |
| `max_size` | Max Size | int | no | yes | Number of characters for the data to be considered large. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data_output` | Output | JSON |
| `dataframe_output` | Output | Table |
| `message_output` | Output | Message |

### Smart Router (`SmartRouterComponent`)

Routes an input message with a language model or a decision model.

Index name: `SmartRouter`

Module: `lfx.components.llm_operations.llm_conditional_router.SmartRouterComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `routing_mode` | Routing Mode | str | no | no |  |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `input_text` | Input | str: Message | yes | no | The primary text input for the operation. |
| `routes` | Routes | table: DataFrame, Table | yes | no | The routes to choose between. Each needs a Route Name; its Route Description says when it applies, and its Route Message, if set, is sent in place of the input. |
| `message` | Override Output | str: Message | no | yes | Optional override message that will replace both the Input and Output Value for all routes when filled. |
| `enable_else_output` | Include Else Output | bool | no | yes | Include an Else output for cases that don't match any route. Decision Model mode needs it on and connected: it gets answers that aren't sure enough, and evaluation errors when Evaluation Error Action is Route to Else. |
| `custom_prompt` | Additional Instructions | str: Message | no | yes | Additional instructions for LLM-based categorization. These will be added to the base prompt. Use {input_text} for the input text and {routes} for the available categories. |

#### Outputs

None.

### Structured Output (`StructuredOutputComponent`)

Uses an LLM to generate structured data. Ideal for extraction and consistency.

Index name: `StructuredOutput`

Module: `lfx.components.llm_operations.structured_output.StructuredOutputComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `input_value` | Input Message | str: Message | yes | no | The input message to the language model. |
| `system_prompt` | Format Instructions | str: Message | yes | yes | The instructions to the language model for formatting the output. |
| `schema_name` | Schema Name | str: Message | no | yes | Provide a name for the output data schema. |
| `output_schema` | Output Schema | table: DataFrame, Table | yes | no | Define the structure and data types for the model's output. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `structured_output` | Structured Output | JSON |
| `dataframe_output` | Structured Output | Table |

## models_and_agents

### A2A Agent (`A2AAgentComponent`)

Call an A2A (Agent-to-Agent) agent and return its reply. Pick an agent flow in this project, or point at a remote agent by its URL.

Index name: `A2AAgent`

Module: `lfx.components.models_and_agents.a2a_agent.A2AAgentComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `mode` | Mode | tab | no | no | Internal calls another agent flow in this project. External calls a remote A2A agent by its URL. |
| `agent_url` | Agent URL | str: Message | no | no | The remote A2A agent's URL. Paste either its base URL or its /.well-known/agent-card.json card URL; both resolve the same agent. |
| `input_value` | Message | str: Message | yes | no | The message to send to the agent. |
| `api_key` | API Key | str | no | yes | Optional API key sent as x-api-key, for agents that require it. |
| `timeout` | Timeout (s) | int | no | yes | Maximum seconds to wait for the agent's reply. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `response` | Response | Message |

### Agent (`AgentComponent`)

Define the agent's instructions, then enter a task to complete using tools.

Index name: `Agent`

Module: `lfx.components.models_and_agents.agent.AgentComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `system_prompt` | Agent Instructions | str: Message | no | no | System Prompt: Initial instructions and context provided to guide the agent's behavior. Supports dynamic placeholders: {current_date}, {model_name}, {optional_user_context}. |
| `context_id` | Context ID | str: Message | no | yes | The context ID of the chat. Adds an extra layer to the local memory. |
| `n_messages` | Number of Chat History Messages | int | no | yes | Number of chat history messages to retrieve. |
| `max_tokens` | Max Tokens | int | no | yes | Maximum number of tokens to generate. Set to 0 for no explicit limit. Field name varies by provider. |
| `format_instructions` | Output Format Instructions | str: Message | no | yes | Generic Template for structured output formatting. Valid only with Structured response. |
| `output_schema` | Output Schema | table: DataFrame, Table | no | yes | Schema Validation: Define the structure and data types for structured output. No validation if no output schema. |
| `tools` | Tools | other: Tool | no | no | These are the tools that the agent can use to help with tasks. |
| `input_value` | Input | str: Message | no | no | The input provided by the user for the agent to process. |
| `handle_parsing_errors` | Handle Parse Errors | bool | no | yes | Adds tool-execution retry as a safety net. `create_agent` already feeds tool-call validation errors back to the LLM automatically; this flag layers `ToolRetryMiddleware` on top so transient tool runtime failures are retried (max 2 retries). |
| `max_iterations` | Max Iterations | int | no | yes | Maximum number of model calls the agent can make before stopping (maps to `ModelCallLimitMiddleware.run_limit` on the create_agent path). Must be at least 1 — it is a safety cap, never 'unlimited'. |
| `stream` | Stream | bool | no | yes | Stream the response from the model. Streaming works only in Chat. |
| `add_current_date_tool` | Current Date | bool | no | yes | If true, will add a tool to the agent that returns the current date. |
| `add_calculator_tool` | Calculator | bool | no | yes | If true, adds a zero-config arithmetic calculator tool to the agent (safe: only +, -, *, /, ** operators via AST). |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `response` | Response | Message |
| `structured_response` | Structured Response | Data, JSON |

### Embedding Model (`EmbeddingModelComponent`)

Generate embeddings using a specified provider.

Index name: `EmbeddingModel`

Module: `lfx.components.models_and_agents.embedding_model.EmbeddingModelComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `model` | Embedding Model | model: Embeddings | yes | no | Select your model provider |
| `model_name` | Model Name Override | str | no | yes | Optional embedding model name to use instead of the selected model. Can be set from a global variable for runtime model selection. |
| `provider` | Provider Override | str | no | yes | Optional provider to use with Model Name Override. Leave blank to use the selected model's provider. |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `api_base` | API Base URL | str: Message | no | yes | Base URL for the API. Leave empty for default. |
| `dimensions` | Dimensions | int | no | yes | The number of dimensions the resulting output embeddings should have. Only supported by certain models. |
| `chunk_size` | Chunk Size | int | no | yes |  |
| `request_timeout` | Request Timeout | float | no | yes |  |
| `max_retries` | Max Retries | int | no | yes |  |
| `show_progress_bar` | Show Progress Bar | bool | no | yes |  |
| `model_kwargs` | Model Kwargs | dict | no | yes | Additional keyword arguments to pass to the model. Only used by providers that support this parameter (e.g. OpenAI, Google Generative AI). Ignored for providers that do not include it in their parameter mapping. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `embeddings` | Embedding Model | Embeddings |

### Language Model (`LanguageModelComponent`)

Runs a language model given a specified provider.

Module: `lfx.components.models_and_agents.language_model.LanguageModelComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `model` | Language Model | model: LanguageModel | yes | no | Select your model provider |
| `model_name` | Model Name Override | str | no | yes | Optional model name to use instead of the selected model. Can be set from a global variable for runtime model selection. |
| `provider` | Provider Override | str | no | yes | Optional provider to use with Model Name Override. Leave blank to use the selected model's provider. |
| `api_key` | API Key | str | no | yes | Overrides global provider settings. Leave blank to use your pre-configured API Key. |
| `input_value` | Input | str: Message | no | no | The input text to send to the model |
| `system_message` | System Message | str: Message | no | no | A system message that helps set the behavior of the assistant |
| `stream` | Stream | bool | no | yes | Whether to stream the response |
| `temperature` | Temperature | slider | no | yes | Controls randomness in responses |
| `max_tokens` | Max Tokens | int | no | yes | Maximum number of tokens to generate. Set to 0 for no explicit limit. Field name varies by provider. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `text_output` | Model Response | Message |
| `model_output` | Language Model | LanguageModel |

### MCP Tools (`MCPToolsComponent`)

Connect to an MCP server to use its tools.

Index name: `MCPTools`

Module: `lfx.components.models_and_agents.mcp_component.MCPToolsComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `mcp_server` | MCP Server | mcp | no | no | Select the MCP Server that will be used by this component |
| `use_cache` | Use Cached Server | bool | no | yes | Enable caching of MCP Server and tools to improve performance. Disable to always fetch fresh tools and server updates. |
| `verify_ssl` | Verify SSL Certificate | bool | no | yes | Enable SSL certificate verification for HTTPS connections. Disable only for development/testing with self-signed certificates. |
| `headers` | Headers | dict | no | yes | HTTP headers to include with MCP server requests. Useful for authentication (e.g., Authorization header). These headers override any headers configured in the MCP server settings. |
| `tool_execution_timeout` | Tool Execution Timeout (seconds) | float | no | yes | Maximum time to wait for tool execution before timing out. Supports decimal values for sub-second timeouts (e.g., 0.01 for 10ms). Set to 0 to use the system-configured MCP timeout. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `response` | Response | Table |

### Message History (`MemoryComponent`)

Stores or retrieves stored chat messages from Langflow tables or an external memory.

Index name: `Memory`

Module: `lfx.components.models_and_agents.memory.MemoryComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `mode` | Mode | tab | no | no | Operation mode: Store messages or Retrieve messages. |
| `memory` | External Memory | other: Memory | no | yes | Retrieve messages from an external memory. If empty, it will use the Langflow tables. |
| `sender_type` | Sender Type | str | no | yes | Filter by sender type. |
| `sender` | Sender | str: Message | no | yes | The sender of the message. Might be Machine or User. If empty, the current sender parameter will be used. |
| `n_messages` | Number of Messages | int | no | yes | Number of messages to retrieve. |
| `session_id` | Session ID | str: Message | no | yes | The session ID of the chat. If empty, the current session ID parameter will be used. |
| `context_id` | Context ID | str: Message | no | yes | The context ID of the chat. Adds an extra layer to the local memory. |
| `order` | Order | str | yes | yes | Order of the messages. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `messages_text` | Messages | Message |
| `dataframe` | Table | Table |

### Prompt Template (`PromptComponent`)

Create a prompt template with dynamic variables.

Index name: `Prompt Template`

Module: `lfx.components.models_and_agents.prompt.PromptComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `template` | Template | prompt | no | no |  |
| `use_double_brackets` | Use Double Brackets | bool | no | yes | Use {{variable}} syntax instead of {variable}. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `prompt` | Prompt | Message |

## processing

### Alter Metadata (`AlterMetadataComponent`)

Adds/Removes Metadata Dictionary on inputs

Index name: `AlterMetadata`

Module: `lfx.components.processing.alter_metadata.AlterMetadataComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | other: Message, Data, JSON | no | no | Object(s) to which Metadata should be added |
| `text_in` | User Text | str | no | no | Text input; value will be in 'text' attribute of Data object. Empty text entries are ignored. |
| `metadata` | Metadata | NestedDict: Data, JSON | yes | no | Metadata to add to each object |
| `remove_fields` | Fields to Remove | str: Message | no | no | Metadata Fields to Remove |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | JSON | JSON |
| `dataframe` | Table | Table |

### Combine Text (`CombineTextComponent`)

Concatenate two text sources into a single text chunk using a specified delimiter.

Index name: `CombineText`

Module: `lfx.components.processing.combine_text.CombineTextComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `text1` | First Text | str: Message | no | no | The first text input to concatenate. |
| `text2` | Second Text | str: Message | no | no | The second text input to concatenate. |
| `delimiter` | Delimiter | str: Message | no | no | A string used to separate the two text inputs. Defaults to a whitespace. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `combined_text` | Combined Text | Message |

### Create Data (`CreateDataComponent`)

Dynamically create a Data with a specified number of fields.

Index name: `CreateData`

Module: `lfx.components.processing.create_data.CreateDataComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `number_of_fields` | Number of Fields | int | no | no | Number of fields to be added to the record. |
| `text_key` | Text Key | str: Message | no | yes | Key that identifies the field to be used as the text content. |
| `text_key_validator` | Text Key Validator | bool | no | yes | If enabled, checks if the given 'Text Key' is present in the given 'Data'. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | JSON | JSON |

### Create List (`CreateListComponent`)

Creates a list of texts.

Index name: `CreateList`

Module: `lfx.components.processing.create_list.CreateListComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `texts` | Texts | str | no | no | Enter one or more texts. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `list` | JSON List | JSON |
| `dataframe` | Table | Table |

### Keyword Search (`DataFrameKeywordSearch`)

Search for keywords in a DataFrame column using any/all/coverage matching

Module: `lfx.components.processing.dataframe_keyword_search.DataFrameKeywordSearch`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `dataframe` | Table | other: DataFrame, Table | no | no | Input table to search |
| `column` | Column | str: Message | no | no | Column name to search in. Valid columns: 'file_path' (component file path) and 'text' (component source code). |
| `keywords` | Keywords | str: Message | no | no | Keywords to search for |
| `match_type` | Match Type | str | no | no | 'any' = OR logic, 'all' = AND logic, 'coverage' = keyword coverage ranking |
| `case_sensitive` | Case Sensitive | bool | no | yes | Whether search is case-sensitive |
| `number_candidates` | Number of Candidates | int | no | no | The number of candidates to filter and return in the dataframe output |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `result` | Filtered DataFrame | Table |

### Table Operations (`DataFrameOperationsComponent`)

Perform various operations on a Table.

Index name: `DataFrameOperations`

Module: `lfx.components.processing.dataframe_operations.DataFrameOperationsComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `df` | Table | other: DataFrame, Table | yes | no | The input DataFrame to operate on. Connect multiple DataFrames for merge or concatenate operations. |
| `operation` | Operation | sortableList | no | no | Select the DataFrame operation to perform. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `output` | Table | Table |

### JSON Operations (`DataOperationsComponent`)

Perform various operations on a JSON object.

Index name: `DataOperations`

Module: `lfx.components.processing.data_operations.DataOperationsComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data` | JSON | other: Data, JSON | yes | no | Data object to filter. |
| `operations` | Operations | sortableList | no | no | List of operations to perform on the data. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data_output` | JSON | JSON |

### Data → DataFrame (`DataToDataFrameComponent`)

Converts one or multiple Data objects into a DataFrame. Each Data object corresponds to one row. Fields from `.data` become columns, and the `.text` (if present) is placed in a 'text' column.

Index name: `DataToDataFrame`

Module: `lfx.components.processing.data_to_dataframe.DataToDataFrameComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data_list` | Data or Data List | other: Data, JSON | no | no | One or multiple Data objects to transform into a DataFrame. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `dataframe` | Table | Table |

### Dynamic Create Data (`DynamicCreateDataComponent`)

Dynamically create a Data with a specified number of fields.

Index name: `DynamicCreateData`

Module: `lfx.components.processing.dynamic_create_data.DynamicCreateDataComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `form_fields` | Input Configuration | table: DataFrame, Table | no | no | Define the dynamic form fields. Each row creates a new input field that can connect to other components. |
| `include_metadata` | Include Metadata | bool | no | yes | Include form configuration metadata in the output. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `form_data` | JSON | JSON |
| `message` | Message | Message |

### Extract Key (`ExtractDataKeyComponent`)

Extract a specific key from a Data object or a list of Data objects and return the extracted value(s) as Data object(s).

Index name: `ExtractaKey`

Module: `lfx.components.processing.extract_key.ExtractDataKeyComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data_input` | Data Input | other: Data, JSON | no | no | The Data object or list of Data objects to extract the key from. |
| `key` | Key to Extract | str | no | no | The key in the Data object(s) to extract. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `extracted_data` | Extracted Data | JSON |

### Filter Data (`FilterDataComponent`)

Filters a Data object based on a list of keys.

Index name: `FilterData`

Module: `lfx.components.processing.filter_data.FilterDataComponent`

Legacy: yes

Beta: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data` | JSON | other: Data, JSON | no | no | Data object to filter. |
| `filter_criteria` | Filter Criteria | str: Message | no | no | List of keys to filter by. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `filtered_data` | Filtered Data | JSON |

### Filter Values (`DataFilterComponent`)

Filter a list of data items based on a specified key, filter value, and comparison operator. Check advanced options to select match comparison.

Index name: `FilterDataValues`

Module: `lfx.components.processing.filter_data_values.DataFilterComponent`

Legacy: yes

Beta: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_data` | Input Data | other: Data, JSON | no | no | The list of data items to filter. |
| `filter_key` | Filter Key | str: Data, JSON | no | no | The key to filter on (e.g., 'route'). |
| `filter_value` | Filter Value | str: Data, JSON | no | no | The value to filter by (e.g., 'CMIP'). |
| `operator` | Comparison Operator | str | no | yes | The operator to apply for comparing the values. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `filtered_data` | Filtered Data | JSON |

### JSON Cleaner (`JSONCleaner`)

Cleans the messy and sometimes incorrect JSON strings produced by LLMs so that they are fully compliant with the JSON spec.

Module: `lfx.components.processing.json_cleaner.JSONCleaner`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `json_str` | JSON String | str: Message | yes | no | The JSON string to be cleaned. |
| `remove_control_chars` | Remove Control Characters | bool | no | no | Remove control characters from the JSON string. |
| `normalize_unicode` | Normalize Unicode | bool | no | no | Normalize Unicode characters in the JSON string. |
| `validate_json` | Validate JSON | bool | no | no | Validate the JSON string to ensure it is well-formed. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `output` | Cleaned JSON String | Message |

### Combine Data (`MergeDataComponent`)

Combines data using different operations

Module: `lfx.components.processing.merge_data.MergeDataComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data_inputs` | Data Inputs | other: Data, JSON | yes | no | Data to combine |
| `operation` | Operation Type | str | no | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `combined_data` | Table | Table |

### Message to Data (`MessageToDataComponent`)

Convert a Message object to a Data object

Index name: `MessagetoData`

Module: `lfx.components.processing.message_to_data.MessageToDataComponent`

Legacy: yes

Beta: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `message` | Message | str: Message | no | no | The Message object to convert to a Data object |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | JSON | JSON |

### Data Operations (`OperationsComponent`)

Perform operations on Text, JSON, and Tables from a single component.

Index name: `Operations`

Module: `lfx.components.processing.operations.OperationsComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_type` | Input Type | tab | no | no | Select the type of input to operate on. |
| `text_input` | Text | str: Message | no | no | The input text to process. |
| `operation` | Operation | sortableList | no | no | Select the operation to perform. The matching fields and output appear once you choose one. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `message_output` | Message | Message |

### Output Parser (`OutputParserComponent`)

Transforms the output of an LLM into a specified format.

Index name: `OutputParser`

Module: `lfx.components.processing.output_parser.OutputParserComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `parser_type` | Parser | str | no | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `format_instructions` | Format Instructions | Message |
| `output_parser` | Output Parser | OutputParser |

### Data to Message (`ParseDataComponent`)

Convert Data objects into Messages using any {field_name} from input data.

Index name: `ParseData`

Module: `lfx.components.processing.parse_data.ParseDataComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data` | JSON | other: Data, JSON | yes | no | The data to convert to text. |
| `template` | Template | str: Message | yes | no | The template to use for formatting the data. It can contain the keys {text}, {data} or any other key in the Data. |
| `sep` | Separator | str | no | yes |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `text` | Message | Message |
| `data_list` | JSON List | JSON |

### Parse DataFrame (`ParseDataFrameComponent`)

Convert a DataFrame into plain text following a specified template. Each column in the DataFrame is treated as a possible template key, e.g. {col_name}.

Index name: `ParseDataFrame`

Module: `lfx.components.processing.parse_dataframe.ParseDataFrameComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `df` | Table | other: DataFrame, Table | no | no | The DataFrame to convert to text rows. |
| `template` | Template | str: Message | no | no | The template for formatting each row. Use placeholders matching column names in the DataFrame, for example '{col1}', '{col2}'. |
| `sep` | Separator | str | no | yes | String that joins all row texts when building the single Text output. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `text` | Text | Message |

### Parse JSON (`ParseJSONDataComponent`)

Convert and extract JSON fields.

Index name: `ParseJSONData`

Module: `lfx.components.processing.parse_json_data.ParseJSONDataComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | other: Message, Data, JSON | yes | no | Data object to filter. |
| `query` | JQ Query | str: Message | yes | no | JQ Query to filter the data. The input is always a JSON list. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `filtered_data` | Filtered Data | JSON |

### Parser (`ParserComponent`)

Extracts text using a template.

Module: `lfx.components.processing.parser.ParserComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_data` | JSON or Table | other: DataFrame, Table, Data, JSON | yes | no | Accepts a DataFrame, a Data object, or a list of Data objects. |
| `mode` | Mode | tab | no | no | Convert into raw string instead of using a template. |
| `pattern` | Template | str: Message | yes | no | Use top-level JSON keys or Table column names in curly braces. For example: `Name: {Name}, Age: {Age}, Country: {Country}` |
| `sep` | Separator | str: Message | no | yes | String used to separate rows/items. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `parsed_text` | Parsed Text | Message |

### Regex Extractor (`RegexExtractorComponent`)

Extract patterns from text using regular expressions.

Module: `lfx.components.processing.regex.RegexExtractorComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_text` | Input Text | str: Message | yes | no | The text to analyze |
| `pattern` | Regex Pattern | str: Message | yes | no | The regular expression pattern to match |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | JSON | JSON |
| `text` | Message | Message |

### Select Data (`SelectDataComponent`)

Select a single data from a list of data.

Index name: `SelectData`

Module: `lfx.components.processing.select_data.SelectDataComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data_list` | JSON List | other: Data, JSON | no | no | List of data to select from. |
| `data_index` | Data Index | int | no | no | Index of the data to select. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `selected_data` | Selected Data | JSON |

### Split Text (`SplitTextComponent`)

Split text into chunks based on specified criteria.

Index name: `SplitText`

Module: `lfx.components.processing.split_text.SplitTextComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `data_inputs` | Input | other: Data, JSON, DataFrame, Table, Message | yes | no | The data with texts to split in chunks. |
| `chunk_overlap` | Chunk Overlap | int | no | no | Number of characters to overlap between chunks. |
| `chunk_size` | Chunk Size | int | no | no | The maximum length of each chunk. Text is first split by separator, then chunks are merged up to this size. Individual splits larger than this won't be further divided. |
| `separator` | Separator | str: Message | no | no | The character to split on. Use \n for newline. Examples: \n\n for paragraphs, \n for lines, . for sentences |
| `text_key` | Text Key | str: Message | no | yes | The key to use for the text column. |
| `keep_separator` | Keep Separator | str | no | yes | Whether to keep the separator in the output chunks and where to place it. |
| `clean_output` | Clean Output | bool | no | yes | When enabled, only the text column is included in the output. Metadata columns are removed. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `dataframe` | Chunks | Table |

### Message Store (`MessageStoreComponent`)

Stores a chat message or text into Langflow tables or an external memory.

Index name: `StoreMessage`

Module: `lfx.components.processing.store_message.MessageStoreComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `message` | Message | str: Message | yes | no | The chat message to be stored. |
| `memory` | External Memory | other: Memory | no | no | The external memory to store the message. If empty, it will use the Langflow tables. |
| `sender` | Sender | str: Message | no | yes | The sender of the message. Might be Machine or User. If empty, the current sender parameter will be used. |
| `sender_name` | Sender Name | str: Message | no | yes | The name of the sender. Might be AI or User. If empty, the current sender parameter will be used. |
| `session_id` | Session ID | str: Message | no | yes | The session ID of the chat. If empty, the current session ID parameter will be used. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `stored_messages` | Stored Messages | Message |

### Text Operations (`TextOperations`)

Perform various text processing operations including text-to-DataFrame conversion.

Module: `lfx.components.processing.text_operations.TextOperations`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `text_input` | Text Input | str: Message | yes | no | The input text to process. |
| `operation` | Operation | sortableList | no | no | Select the text operation to perform. |

#### Outputs

None.

### Type Convert (`TypeConverterComponent`)

Convert between different types (Message, JSON, Table)

Module: `lfx.components.processing.converter.TypeConverterComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_data` | Input | other: Message, Data, JSON, DataFrame, Table | yes | no | Accept Message, JSON or Table as input |
| `auto_parse` | Auto Parse | bool | no | yes | Detect and convert JSON/CSV strings automatically. |
| `output_type` | Output Type | tab | no | no | Select the desired output data type |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `message_output` | Message Output | Message |
| `data_output` | JSON Output | JSON |
| `dataframe_output` | Table Output | Table |

### Update Data (`UpdateDataComponent`)

Dynamically update or append data with the specified fields.

Index name: `UpdateData`

Module: `lfx.components.processing.update_data.UpdateDataComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `old_data` | JSON | other: Data, JSON | yes | no | The record to update. |
| `number_of_fields` | Number of Fields | int | no | no | Number of fields to be added to the record. |
| `text_key` | Text Key | str: Message | no | yes | Key that identifies the field to be used as the text content. |
| `text_key_validator` | Text Key Validator | bool | no | yes | If enabled, checks if the given 'Text Key' is present in the given 'Data'. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `data` | JSON | JSON |

## prototypes

### Python Function (`PythonFunctionComponent`)

Define and execute a Python function that returns a Data object or a Message.

Index name: `PythonFunction`

Module: `lfx.components.prototypes.python_function.PythonFunctionComponent`

Legacy: yes

#### Inputs

None.

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `function_output` | Function Callable | Callable |
| `function_output_data` | Function Output (JSON) | JSON |
| `function_output_str` | Function Output (Message) | Message |

## tools

### Calculator (`CalculatorToolComponent`)

Perform basic arithmetic operations on a given expression.

Index name: `CalculatorTool`

Module: `lfx.components.tools.calculator.CalculatorToolComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `expression` | Expression | str: Message | no | no | The arithmetic expression to evaluate (e.g., '4*4*(33/22)+12-20'). |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `api_run_model` | JSON | JSON |
| `api_build_tool` | Tool | Tool |

### Google Search API [DEPRECATED] (`GoogleSearchAPIComponent`)

Call Google Search API.

Index name: `GoogleSearchAPI`

Module: `lfx.components.tools.google_search_api.GoogleSearchAPIComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `google_api_key` | Google API Key | str | yes | no |  |
| `google_cse_id` | Google CSE ID | str | yes | no |  |
| `input_value` | Input | str: Message | no | no |  |
| `k` | Number of results | int | yes | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `api_run_model` | JSON | JSON |
| `api_build_tool` | Tool | Tool |

### Google Serper API [DEPRECATED] (`GoogleSerperAPIComponent`)

Call the Serper.dev Google Search API.

Index name: `GoogleSerperAPI`

Module: `lfx.components.tools.google_serper_api.GoogleSerperAPIComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `serper_api_key` | Serper API Key | str | yes | no |  |
| `query` | Query | str: Message | no | no |  |
| `k` | Number of results | int | yes | no |  |
| `query_type` | Query Type | str | no | no |  |
| `query_params` | Query Params | dict | no | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `api_run_model` | JSON | JSON |
| `api_build_tool` | Tool | Tool |

### Python REPL (`PythonREPLToolComponent`)

A tool for running Python code in a REPL environment.

Index name: `PythonREPLTool`

Module: `lfx.components.tools.python_repl.PythonREPLToolComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `name` | Tool Name | str | no | no | The name of the tool. |
| `description` | Tool Description | str | no | no | A description of the tool. |
| `global_imports` | Global Imports | str | no | no | A comma-separated list of modules to import globally. Without a sandbox, only math, json, and statistics are supported. Other modules, including numpy and pandas, require an isolated sandbox configured by the server administrator. |
| `python_code` | Python Code | str | no | no | The Python code to execute. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `api_run_model` | JSON | JSON |
| `api_build_tool` | Tool | Tool |

### SearXNG Search (`SearXNGToolComponent`)

A component that searches for tools using SearXNG.

Index name: `SearXNGTool`

Module: `lfx.components.tools.searxng.SearXNGToolComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `url` | URL | str: Message | yes | no |  |
| `max_results` | Max Results | int | yes | no |  |
| `categories` | Categories | str | no | no |  |
| `language` | Language | str | no | no |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `result_tool` | Tool | Tool |

### Search API (`SearchAPIComponent`)

Call the searchapi.io API with result limiting

Index name: `SearchAPI`

Module: `lfx.components.tools.search_api.SearchAPIComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `engine` | Engine | str: Message | no | no |  |
| `api_key` | SearchAPI API Key | str | yes | no |  |
| `input_value` | Input | str: Message | no | no |  |
| `search_params` | Search parameters | dict | no | yes |  |
| `max_results` | Max Results | int | no | yes |  |
| `max_snippet_length` | Max Snippet Length | int | no | yes |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `api_run_model` | JSON | JSON |
| `api_build_tool` | Tool | Tool |

### Serp Search API (`SerpAPIComponent`)

Call Serp Search API with result limiting

Index name: `SerpAPI`

Module: `lfx.components.tools.serp_api.SerpAPIComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `serpapi_api_key` | SerpAPI API Key | str | yes | no |  |
| `input_value` | Input | str: Message | no | no |  |
| `search_params` | Parameters | dict | no | yes |  |
| `max_results` | Max Results | int | no | yes |  |
| `max_snippet_length` | Max Snippet Length | int | no | yes |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `api_run_model` | JSON | JSON |
| `api_build_tool` | Tool | Tool |

### Wikidata API (`WikidataAPIComponent`)

Performs a search using the Wikidata API.

Index name: `WikidataAPI`

Module: `lfx.components.tools.wikidata_api.WikidataAPIComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `query` | Query | str: Message | yes | no | The text query for similarity search on Wikidata. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `api_run_model` | JSON | JSON |
| `api_build_tool` | Tool | Tool |

### Wikipedia API (`WikipediaAPIComponent`)

Call Wikipedia API.

Index name: `WikipediaAPI`

Module: `lfx.components.tools.wikipedia_api.WikipediaAPIComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `input_value` | Input | str: Message | no | no |  |
| `lang` | Language | str: Message | no | no |  |
| `k` | Number of results | int | yes | no |  |
| `load_all_available_meta` | Load all available meta | bool | no | yes |  |
| `doc_content_chars_max` | Document content characters max | int | no | yes |  |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `api_run_model` | JSON | JSON |
| `api_build_tool` | Tool | Tool |

### Yahoo! Finance (`YfinanceToolComponent`)

Uses [yfinance](https://pypi.org/project/yfinance/) (unofficial package) to access financial data and market information from Yahoo! Finance.

Index name: `YahooFinanceTool`

Module: `lfx.components.tools.yahoo_finance.YfinanceToolComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `symbol` | Stock Symbol | str: Message | no | no | The stock symbol to retrieve data for (e.g., AAPL, GOOG). |
| `method` | Data Method | str | no | no | The type of data to retrieve. |
| `num_news` | Number of News | int | no | no | The number of news articles to retrieve (only applicable for get_news). |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `api_run_model` | JSON | JSON |
| `api_build_tool` | Tool | Tool |

## triggers

### Inbound Webhook (`InboundWebhookTriggerComponent`)

Run this flow when a signed HTTP request arrives at this trigger's own URL.

Index name: `InboundWebhookTrigger`

Module: `lfx.components.triggers.inbound_webhook_trigger.InboundWebhookTriggerComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `event_payload` | Event | str | no | yes | Set by the server when this trigger fires: the JSON event the run was started with. Leave it empty; a manual run simply reports that no trigger event was present. Paste an event here to rehearse the downstream flow by hand. |
| `payload_schema` | Payload schema | str | no | yes | Optional JSON object describing the body you expect. Leave empty to accept any JSON body. It documents the contract for whoever calls this webhook; it does not replace the signature check. |
| `share_session` | Share session across deliveries | bool | no | yes | Off: every delivery gets its own session. On: all deliveries share one session, so an agent downstream keeps memory between calls. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `trigger_event` | Event | JSON |

### Schedule (`ScheduleTriggerComponent`)

Run this flow on a schedule, evaluated in a timezone you choose.

Index name: `ScheduleTrigger`

Module: `lfx.components.triggers.schedule_trigger.ScheduleTriggerComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `event_payload` | Event | str | no | yes | Set by the server when this trigger fires: the JSON event the run was started with. Leave it empty; a manual run simply reports that no trigger event was present. Paste an event here to rehearse the downstream flow by hand. |
| `schedule_type` | Schedule type | str | no | no | How often the flow runs. Pick Custom (cron) to write a cron expression. |
| `days_of_week` | Days of the week | str | no | no |  |
| `times_of_day` | Time of day | str | no | no | In the timezone below. Add more times to run the flow several times a day. |
| `timezone` | Timezone | str | yes | no | The schedule runs in this timezone. Daylight-saving changes are applied, so 08:00 stays 08:00 local. |
| `catchup_policy` | After downtime | str | no | yes | What to do with ticks missed while the server was down. 'coalesce' runs once and reports the ticks that were missed; 'skip' waits for the next scheduled time. |
| `share_session` | Share session across runs | bool | no | yes | Off: every run gets its own session. On: all runs share one session, so an agent downstream keeps memory between ticks. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `trigger_event` | Event | JSON |

## utilities

### Calculator (`CalculatorComponent`)

Perform basic arithmetic operations on a given expression.

Module: `lfx.components.utilities.calculator_core.CalculatorComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `expression` | Expression | str: Message | no | no | The arithmetic expression to evaluate (e.g., '4*4*(33/22)+12-20'). |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `result` | JSON | JSON |

### Current Date (`CurrentDateComponent`)

Returns the current date and time in the selected timezone.

Index name: `CurrentDate`

Module: `lfx.components.utilities.current_date.CurrentDateComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `timezone` | Timezone | str | no | no | Select the timezone for the current date and time. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `current_date` | Current Date | Message |

### ID Generator (`IDGeneratorComponent`)

Generates a unique ID.

Index name: `IDGenerator`

Module: `lfx.components.utilities.id_generator.IDGeneratorComponent`

Legacy: yes

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `unique_id` | Value | str: Message | no | no | The generated unique ID. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `id` | ID | Message |

### Python Interpreter (`PythonREPLComponent`)

Run Python code with optional imports. Use print() to see the output.

Module: `lfx.components.utilities.python_repl_core.PythonREPLComponent`

#### Inputs

| Name | Display name | Type | Required | Advanced | Description |
| --- | --- | --- | --- | --- | --- |
| `global_imports` | Global Imports | str | yes | no | A comma-separated list of modules to import globally. Without a sandbox, only math, json, and statistics are supported. Other modules, including numpy and pandas, require an isolated sandbox configured by the server administrator. |
| `python_code` | Python Code | str: Message | yes | no | The Python code to execute. By default only modules specified in Global Imports can be used. When a sandbox backend is configured (LANGFLOW_SANDBOX_BACKEND), the code runs in an isolated microVM instead and may import any module available in the sandbox image. |

#### Outputs

| Name | Display name | Types |
| --- | --- | --- |
| `results` | Results | JSON |
