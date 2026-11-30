# 永續報告書文字擷取工具（esg-text-extractor）

把台灣上市櫃公司的永續報告書（PDF）轉成**可以直接做文字探勘的乾淨語料**。

- **先讀 PDF 文字層**。大多數報告書是設計軟體直接輸出的 PDF，文字層比 OCR 準、也快上百倍。
- **文字層壞掉或是掃描頁才做 OCR**。先用本機 RapidOCR（免費、離線），信心低的「可疑頁」再送 Claude 重新辨識，並和本機結果交叉比對。
- **自動清理會干擾文字探勘的內容**，包括康熙部首亂碼、假粗體重疊字、頁首頁尾、目錄、GRI/SASB/TCFD 對照表、確信聲明與表格。
- **CKIP 斷詞**：斷詞後再把 ESG 專有名詞合併回來（例如範疇三、淨零排放）。
- **研究可追溯**：每段文字都記錄頁碼和來源（文字層／本機 OCR／Claude），也記錄軟體版本與參數。

---

## 1. 安裝（Windows）

1. 安裝 [Python 3.12](https://www.python.org/downloads/)。安裝畫面記得勾選 **Add python.exe to PATH**。
2. 雙擊 `install.bat`，會自動建立獨立環境並安裝所需套件。過程中會詢問是否安裝 CKIP 斷詞（需下載約 1–3GB）。
3. 之後的使用方式：
   - 雙擊 `run_gui.bat`：開啟瀏覽器介面（拖放 PDF、檢查品質）。
   - 雙擊 `open_terminal.bat`：開啟命令列（大量處理建議用這個）。

Mac 或 Linux 的安裝方式：

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .            # 加上 CKIP：pip install -e ".[ckip]"
```

## 2. 快速開始

**瀏覽器介面**：雙擊 `run_gui.bat`，依序操作上方 5 個分頁：① 掃描 → ② 本機 OCR → ③ Claude → ④ 品質檢查 → ⑤ 匯出。

**命令列**（在 `open_terminal.bat` 開啟的視窗中執行）：

```bat
python -m esg_extract scan D:\永續報告書          REM 免費：判斷每頁要不要 OCR、估算費用
python -m esg_extract ocr-local                   REM 免費：本機 OCR（可隔夜跑、可中斷續跑）
python -m esg_extract pilot --n 30                REM 約 US$1：抽 30 頁比較 Sonnet / Haiku / 本機 OCR
python -m esg_extract claude-submit --dry-run     REM 只估算，不送出
python -m esg_extract claude-submit               REM 送出可疑頁（Batch 半價）
python -m esg_extract claude-collect --wait       REM 等待並收回結果
python -m esg_extract build                       REM 組裝語料
python -m esg_extract segment                     REM CKIP 斷詞
```

所有進度都存在 `esg_work\state.sqlite`。**任何步驟中斷後重跑都會接續**，已完成的檔案和頁面不會重做。

- 報告書以檔案內容辨識，所以檔案改名、搬到別的資料夾都不會重做；內容完全相同的重複檔案只會處理一次。
- 工作資料夾請放在本機硬碟，不要放在網路磁碟或雲端同步資料夾（例如 OneDrive 同步中的資料夾），以免資料庫被鎖住。

## 3. 處理 2,200 份報告的建議流程

| 步驟 | 指令 | 花費 | 時間（一般筆電） |
|---|---|---|---|
| 1. 掃描 | `scan <資料夾> --workers 4` | 免費 | 約 1–3 小時 |
| 2. 確認中繼資料 | 編輯 `esg_work\metadata_draft.csv`，另存為 `metadata.csv` | 免費 | 依人工時間 |
| 3. 本機 OCR | `ocr-local --workers 2` | 免費 | 每頁約 2–5 秒，需 OCR 的頁多時可分幾晚跑 |
| 4. 試點 | `pilot --n 30`，打開 `esg_work\pilot\report.html` 對照 | 約 US$1 | 幾分鐘 |
| 5. Claude | `claude-submit` → 隔 1 小時左右執行 `claude-collect` | 受每月預算限制 | 每批通常 1 小時內完成 |
| 6. 組裝 | `build` | 免費 | 數十分鐘 |
| 7. 斷詞 | `segment`（建議用 GPU 或 Colab） | 免費 | CPU 可能需要數天，GPU 約數小時 |

**費用**：送進 Claude 的只有「需要 OCR 且本機結果可疑」的頁。第 1 步完成後，`scan` 和 `summary` 會依實際頁數估算各模型的費用。
以 Sonnet 5.5 搭配 Batch 半價、關閉思考計算，約每千頁 US$13–18；Haiku 5.5 約每千頁 US$1 以下。

**每月預算**：預設上限 US$100。額度用完會自動停止，下個預算週期再執行一次 `claude-submit` 就會從上次停下的地方接續。

**Batch 結果只保留 29 天**，送出後請記得執行 `claude-collect`。失敗或逾時的頁面會自動列回待送清單，最多重試 2 次。

## 4. 設定 Claude API（使用 Max 方案內含的每月 US$100 額度）

1. 到 claude.ai 的 **設定 → 帳單（Billing）→ API credits**，把一個 Claude Console 組織連結到你的 Max 方案。每月額度會自動進到那個組織。
   - 這筆額度不能用在 Claude Code。
   - 額度每月到期，不會累積。
2. 到 [Claude Console](https://platform.claude.com/) 建立 API 金鑰。
3. 二擇一設定金鑰：
   - 在介面的「③ Claude」分頁輸入。
   - 把 `.env.example` 複製成 `esg_work\.env`，填入金鑰。
   - **不要把 `.env` 分享給別人，也不要上傳。**
4. 建議在 Console 為這個專案開一個專用 workspace 並設定 **spend limit**，作為花費的硬上限，和本工具的預算控管雙重保險。
5. 把 `config.toml` 的 `budget_period_start_day` 改成你的 Max 帳單日，讓預算週期和額度發放日對齊。
   - 若你有另外申請研究用 credit，可以提高 `monthly_budget_usd`。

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
| `errors.csv` / `spend.csv` | 錯誤紀錄／每次 Claude 呼叫的 tokens 與費用 |
| `manifest.json` | 工具版本、套件版本、模型 ID、全部參數（寫研究方法時引用） |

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
| 全形英數（`２０２３`、`ＣＯ２`） | 轉為半形；中文標點維持全形 |
| 斷行 | 中文接起來不加空白，英文補空白並處理連字號斷字，條列項目保留換行 |
| 頁首頁尾、頁碼、側邊章節標籤 | 偵測在頁面邊緣、且重複出現在 3 頁以上的文字 |
| 處理中斷、單一壞檔 | 中斷後接續；壞檔記錄到 `errors.csv`，不會讓整批停下來 |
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
python -m pytest -q                  # 測試會自動產生模擬報告書，不需要網路、不會呼叫 API
python tests/make_fixtures.py out/   # 另外產生測試用 PDF
```
