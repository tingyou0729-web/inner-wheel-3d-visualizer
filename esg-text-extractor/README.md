# 永續報告書文字擷取工具（esg-text-extractor）

把台灣上市櫃公司的永續報告書（PDF）轉成**可以直接做文字探勘的乾淨語料**。

- **先讀 PDF 文字層**。大多數報告書是設計軟體直接輸出的 PDF，文字層比 OCR 準、也快上百倍。
- **文字層壞掉或是掃描頁才做 OCR**。先用本機 RapidOCR（免費、離線），信心低的「可疑頁」再送 Claude 重新辨識，並和本機結果交叉比對。
  Claude 使用**你自己的 Claude Pro／Max 訂閱用量**（用帳號登入，不需要 API 金鑰）。
- **自動清理會干擾文字探勘的內容**，包括康熙部首亂碼、假粗體重疊字、頁首頁尾、目錄、GRI/SASB/TCFD 對照表、確信聲明與表格。
- **CKIP 斷詞**：斷詞後再把 ESG 專有名詞合併回來（例如範疇三、淨零排放）。
- **研究可追溯**：每段文字都記錄頁碼和來源（文字層／本機 OCR／Claude），也記錄軟體版本與參數。

---

## 1. 安裝（Windows）

1. 安裝 [Python 3.12](https://www.python.org/downloads/)。安裝畫面記得勾選 **Add python.exe to PATH**。
2. 雙擊 `install.bat`，會自動建立獨立環境並安裝所需套件。過程中會詢問是否安裝 CKIP 斷詞（需下載約 1–3GB）。
3. 第一次使用前登入 Claude（只需一次）：雙擊 `open_terminal.bat`，輸入 `python -m esg_extract claude-login`，在跳出的瀏覽器用你的 Claude 帳號登入。
   - 不需要另外安裝 Claude Code，`claude-agent-sdk` 已內建。
4. 之後的使用方式：
   - 雙擊 `run_gui.bat`：開啟瀏覽器介面（拖放 PDF、檢查品質）。
   - 雙擊 `open_terminal.bat`：開啟命令列（大量處理建議用這個）。

**更新到新版**：
1. 關閉 `run_gui.bat` 的黑色視窗。只重新整理瀏覽器不夠，伺服器會繼續執行記憶體裡的舊程式。
2. 把新版 zip 直接放進這個資料夾（不用解壓），雙擊 `update.bat`。
3. 確認最後顯示的版本號。`.venv`、`esg_work` 與 `config.toml` 不會被更動。

手動更新時注意：Windows「解壓縮全部」會多包一層資料夾。要把**裡面**那層 `esg-text-extractor` 的內容覆蓋過來，並在詢問時選「取代」。

Mac 或 Linux 的安裝方式：

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .            # 加上 CKIP：pip install -e ".[ckip]"
```

## 2. 快速開始

**瀏覽器介面**：雙擊 `run_gui.bat`，依序操作上方 5 個分頁：① 掃描 → ② 本機 OCR → ③ Claude → ④ 品質檢查 → ⑤ 匯出。

**命令列**（在 `open_terminal.bat` 開啟的視窗中執行）：

```bat
python -m esg_extract scan D:\永續報告書          REM 判斷每頁要不要 OCR
python -m esg_extract ocr-local                   REM 本機 OCR（可隔夜跑、可中斷續跑）
python -m esg_extract claude-check                REM 檢查 Claude 登入狀態（不消耗用量）
python -m esg_extract pilot --n 10                REM 抽 10 頁比較 Sonnet / Haiku / 本機 OCR
python -m esg_extract claude-run --wait           REM 可疑頁送 Claude，撞到用量上限就等重置後接續
python -m esg_extract claude-status               REM 待處理頁數、今日用量、上次撞上限的重置時間
python -m esg_extract build                       REM 組裝語料
python -m esg_extract segment                     REM CKIP 斷詞
```

**已經跑過本機 OCR，結果有簡體字或混進照片裡的文字？** 不用重新辨識，執行 `python -m esg_extract ocr-local --recheck` 套用簡繁修正、標記照片文字並重新判斷可疑頁，再執行 `build` 即可。

所有進度都存在 `esg_work\state.sqlite`。**任何步驟中斷後重跑都會接續**，已完成的檔案和頁面不會重做。

- 報告書以檔案內容辨識，所以檔案改名、搬到別的資料夾都不會重做；內容完全相同的重複檔案只會處理一次。
- 工作資料夾請放在本機硬碟，不要放在網路磁碟或雲端同步資料夾（例如 OneDrive 同步中的資料夾），以免資料庫被鎖住。

## 3. 處理 2,200 份報告的建議流程

| 步驟 | 指令 | 時間（一般筆電） |
|---|---|---|
| 1. 掃描 | `scan <資料夾> --workers 4` | 約 1–3 小時 |
| 2. 確認中繼資料 | 編輯 `esg_work\metadata_draft.csv`，另存為 `metadata.csv` | 依人工時間 |
| 3. 本機 OCR | `ocr-local --workers 2` | 每頁約 2–5 秒，需 OCR 的頁多時可分幾晚跑 |
| 4. 試點 | `pilot --n 10`，打開 `esg_work\pilot\report.html` 對照 | 幾分鐘 |
| 5. Claude | `claude-run --wait`（可隔夜、跨好幾天跑） | 取決於你的訂閱用量上限 |
| 6. 組裝 | `build` | 數十分鐘 |
| 7. 斷詞 | `segment`（建議用 GPU 或 Colab） | CPU 可能需要數天，GPU 約數小時 |

**送 Claude 的量**：只有「需要 OCR 且本機結果可疑」的頁會送出。`scan`／`summary` 會顯示待送頁數與預估 tokens（每頁約 6,000–7,000）。
訂閱用量和 tokens 的換算官方沒有公布，實際一個 5 小時區間能處理幾頁，請先用試點觀察，再用 `claude-status` 追蹤。

## 4. 用 Claude Pro 訂閱處理難頁

1. **登入**（只需一次）：`python -m esg_extract claude-login`，在瀏覽器用你的 Claude 帳號登入。之後用 `claude-check` 確認狀態，這個指令不消耗用量。
2. **試點**：`pilot --n 10` 會讓 Sonnet 與 Haiku 各轉錄 10 頁，和本機 OCR 一起放進 `esg_work\pilot\report.html` 對照，並記錄每頁用掉多少 tokens。選好模型後寫進 `config.toml` 的 `model`，**整份語料固定用同一個模型**。
3. **正式處理**：`claude-run --wait`。
   - 依序處理可疑頁，每頁完成就存檔，可隨時中斷（Ctrl+C），重跑會接續。
   - 撞到用量上限時：沒加 `--wait` 會停下並顯示重置時間；加了 `--wait` 會等到重置後自動接續（最多等 `max_wait_hours` 小時）。
   - 失敗的頁會自動重試，最多 2 次；Claude 拒絕轉錄的頁會保留本機 OCR 結果並標記需要人工檢查。

**使用訂閱用量要注意：**
- 用量和你平常使用 Claude、Claude Code **共用**，有 **5 小時** 與 **每週** 上限，官方沒有公布確切數字。程式跑的時候，你自己用 Claude 的額度也會變少。
- 請到 claude.ai 設定確認**沒有開啟「額外用量（usage credits）」**，否則超過訂閱額度後會另外計費。本工具偵測到要改用額外用量時也會自動停止（`stop_on_overage`）。
- 執行時程式會自動移除 `ANTHROPIC_API_KEY`／`ANTHROPIC_AUTH_TOKEN` 環境變數，確保扣的是訂閱用量，而不是 API 計費。
- **想處理更多頁**：改用 Haiku，或把 `config.toml` 的 `max_visual_tokens` 從 4784 調到 2500 左右（每頁用量約少一半，但小字可能變模糊，請用試點確認）。
- 本工具只供**你本人用自己的帳號**使用。請不要把它架成服務讓別人用你的帳號登入；實驗室同學請各自用自己的帳號。

## 5. 輸出檔案（`esg_work\output\`）

| 檔案 | 內容 |
|---|---|
| `reports\<報告ID>\clean.txt` | **文字探勘用**：只保留內文頁的段落，已去除頁首頁尾、頁碼、目錄、對照表、確信聲明、表格與圖表文字 |
| `reports\<報告ID>\full.txt` | 全文，含 `[p.頁碼]` 標記 |
| `reports\<報告ID>\pages.jsonl` | 每頁的完整資訊：來源、品質指標、頁面類型、區塊類型與座標 |
| `reports\<報告ID>\segmented.txt` | CKIP 斷詞結果，詞之間以空白分隔，一段一行 |
| `corpus_paragraphs.csv` | 一段一列：報告ID、代號、公司、年度、頁碼、區塊類型、頁面類型、來源、是否納入 clean、文字 |
| `corpus_reports.csv` | 一份報告一列：中繼資料、頁數、**各來源頁數與 OCR 頁比例**、需人工檢查頁數、字數 |
| `corpus_tokens.jsonl` | 斷詞結果，一段一筆 |
| `qc_pages.csv` | 每頁品質：為何需要 OCR、亂碼率、OCR 信心、Claude 狀態、與本機 OCR 的相似度、是否需人工檢查 |
| `errors.csv` / `claude_usage.csv` | 錯誤紀錄／每次 Claude 呼叫的模型與 tokens（另附 SDK 估算的等值 API 金額，僅供參考，訂閱不會另外收費） |
| `manifest.json` | 工具版本、套件與 Claude Code 版本、模型 ID、全部參數（寫研究方法時引用） |

報告 ID 的命名方式是 `股票代號_報告年度`，例如 `2330_2023`。英文版會加上 `_en`。

所有 CSV 都用 UTF-8（含 BOM），Excel 可以直接開啟，不會亂碼。不過 `corpus_paragraphs.csv` 會很大，**請用 pandas 或 R 讀取**，不要用 Excel 開啟後再存檔：Excel 會截斷超過 32,767 字的儲存格，也可能把股票代號轉成數字。

```python
import pandas as pd
df = pd.read_csv("esg_work/output/corpus_paragraphs.csv", dtype={"stock_code": str})
body = df[df.in_clean == 1]
```

## 6. 研究方法上的注意事項

- **OCR 頁不是隨機分布的**：舊年度、掃描檔、小公司的報告比較容易需要 OCR，而 OCR 的錯誤型態和文字層不同。
  - `corpus_reports.csv` 有 `share_ocr_pages` 欄位，可以當控制變數，或排除 OCR 比例高的報告做穩健性檢驗。
  - `corpus_paragraphs.csv` 的 `method` 欄位記錄每段文字的來源。
- **整個語料只用一套引擎組合**（RapidOCR＋同一個 Claude 模型＋同一版 prompt）。不同引擎的錯誤習慣不同；若分批改用其他模型，引擎差異可能被誤認為研究發現。
  - 若中途更換模型，請在研究方法中說明，並用 `qc_pages.csv` 的來源欄位控制。
- **Claude 可能「順手改寫」原文**。為此 prompt 要求逐字轉錄，程式也會和本機 OCR 交叉比對。下列頁面會標記 `needs_review`，建議抽查：
  - 相似度低
  - 字數差異大
  - 出現簡體字
  - 出現「以下是…」之類的說明文字
- **中繼資料要人工確認**。台股代號和西元年會撞號，例如 2002 中鋼、2023 燁輝。報告年度是報告涵蓋的年度，不等於發布年度。
- **樣板內容**：GRI 對照表等每家都有，會讓主題模型和詞頻偏向這些內容，所以 `clean.txt` 預設排除；`full.txt` 仍保留完整內容。要調整排除範圍，修改 `config.toml` 的 `[build]`。
- **引用頁碼**：`corpus_paragraphs.csv` 的 `page` 是 PDF 的頁序，不一定等於報告上印的頁碼。跨頁 PDF 另有 `half`（L/R）欄位。

## 7. 已處理的常見問題

| 問題 | 處理方式 |
|---|---|
| 康熙部首／相容字（「⼈才」≠「人才」，肉眼看不出差別） | 統一轉成標準字 |
| 字型缺對照表，抽出亂碼或 □ | 偵測亂碼比例，自動改走 OCR |
| 假粗體，抽出「永永續續」 | 依每個字的座標去除重疊字 |
| 多欄與跨頁排版 | 依版面重排閱讀順序，跨頁先左後右 |
| 掃描檔、圖片頁、文字被轉成外框 | 偵測圖片覆蓋率與墨跡後做 OCR |
| 掃描檔自帶品質差的隱形 OCR 層 | 重新 OCR |
| OCR 在中文字間插入空白、`C02e`、`二○二三` | 修正 |
| OCR 把照片裡的文字也讀進來（獎盃、獎牌、獎狀、招牌、產品包裝） | 偵測照片區：數位 PDF 用嵌入圖片的位置，掃描頁用影像紋理。照片裡的文字標成 `figure_text`，預設不進 `clean.txt`（`full.txt` 保留）；照片區內文字很多時視為做成圖片的內文，整區保留。可在 `config.toml` 的 `[photo_text]` 改成 `drop`（完全刪除）或 `keep`。每頁標記行數記在 `qc_pages.csv` 的 `photo_text_lines` |
| 本機 OCR 把繁體字辨識成簡體字形（发展、这里） | 保守的簡轉繁：只改「只會出現在簡體」的字；有歧義的字（干、台、后、里）只在確定是簡體詞時才改，所以「干擾」「台灣」「防制法」不會被改錯。每頁修正字數記在 `qc_pages.csv` 的 `trad_fixes` |
| 全形英數（`２０２３`、`ＣＯ２`） | 轉為半形；中文標點維持全形 |
| 斷行 | 中文接起來不加空白，英文補空白並處理連字號斷字，條列項目保留換行 |
| 頁首頁尾、頁碼、側邊章節標籤 | 偵測在頁面邊緣、且重複出現在 3 頁以上的文字 |
| 處理中斷、單一壞檔 | 中斷後接續；壞檔（包含讀取、存檔階段出錯）記錄到 `errors.csv`，不會讓整批停下來 |
| 字型對照表錯誤，抽出無法編碼的字元（錯誤訊息 `UnicodeEncodeError: surrogates not allowed`） | 抽取時立即修正：成對的組回罕用字，落單的換成替代符號並算進亂碼比例；亂碼多的頁自動改走 OCR |
| Excel／記事本把 `metadata.csv`、`config.toml`、`esg_terms.txt` 存成 Big5、UTF-16 或含 BOM 的 UTF-8 | 讀檔時自動辨識編碼（Excel 的「Unicode 文字」Tab 分隔格式也可以） |
| Windows 終端機中文或特殊字元無法顯示而中斷 | `.bat` 會啟用 Python 的 UTF-8 模式；無法顯示的字元以替代符號輸出，不會讓程式停下 |
| 加密 PDF | 只限制複製的可以正常讀取；需要開啟密碼的會略過並記錄 |

## 8. CKIP 斷詞

- 安裝：`pip install -e ".[ckip]"`。第一次執行會從 HuggingFace 下載模型。
- 有 NVIDIA GPU 時會自動使用 GPU 和 `bert-base`（最準）；只有 CPU 時預設用 `albert-base`。也可以用 `--model albert-tiny` 加速。
- 2,200 份報告在 CPU 上可能要跑好幾天，建議用 Google Colab 的免費 GPU：
  1. 把 `esg_work\output` 和這個資料夾上傳到 Google Drive。
  2. 在 Colab 執行 `pip install -e ".[ckip]"`，再執行 `python -m esg_extract --work <esg_work路徑> segment`。
- ckip-transformers 沒有自訂詞典功能，所以斷詞後會依 `esg_terms.txt` 把切開的專有名詞合併回來。
  - 要增修詞彙，把 `esg_extract\data\esg_terms.txt` 複製到 `esg_work\` 後修改，程式會優先使用工作資料夾裡的版本。

## 9. 已知限制

- **直書文字**：本機 OCR 會標成可疑頁，送 Claude 處理，但閱讀順序可能不完美。
- **複雜的資訊圖表**：文字順序可能跳動。這類文字預設不納入 `clean.txt`。
- **頁首頁尾偵測**：只出現在 1–2 頁的頁首不會被移除。
- **表格**：以啟發式判斷，可能有漏判或誤判。

## 10. 開發與測試

```bash
pip install -e ".[dev]"
python -m pytest -q                  # 測試會自動產生模擬報告書，不需要網路、不會呼叫 Claude
python tests/make_fixtures.py out/   # 另外產生測試用 PDF
```
