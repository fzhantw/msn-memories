# MSN 回憶

**讓跑在自己電腦上的 AI，讀完你十幾年前的 MSN，整理成一條可以翻的時間軸。**

![時間軸：每個月發生的事、最常聊天的人，下面是逐件列出的事件](docs/images/timeline.png)

<sub>畫面裡的人物和對話都是虛構的示範資料。</sub>

## 為什麼做這個

我一直留著一顆舊筆電的硬碟。最近翻裡面的檔案，發現一個資料夾，是我大學時期的 MSN 對話紀錄。原來 MSN 都用明碼把對話存在電腦裡，一個聯絡人一個檔案，打開就能讀。

總共 136 個檔案、43,720 則訊息。對我來說，這是很重要的數位紀錄，但我不可能把一年多的對話從頭看完。所以我想到讓 AI 來讀，也順便測試一下，現在能在自己電腦上跑的模型到底有多行。

可是這些對話裡有很多朋友，我不想把它們整包丟上雲端。於是有了這個專案：**模型在自己的電腦上跑，對話不用離開家。**

跑完之後，我看到一件記了很多年的不爽，原來還有我忘掉的善意；也重看了一次當年無疾而終的緣分。完整的故事寫在這裡：

### 📖 [我讓 AI 讀完我十五年前的 MSN](docs/article.md)

## 先玩玩看

我猜你應該沒有留著 MSN 紀錄，所以準備了一份虛構的大學生活：加入攝影社、麵包店打工、微積分低空飛過，還有一個宿舍明明在反方向的人。

只需要 Python 3.9 以上，不用裝任何套件，也不用裝模型：

```bash
git clone https://github.com/fzhantw/msn-memories.git
cd msn-memories
python3 -m msn_memories demo
```

瀏覽器會自動打開。Windows 請把 `python3` 換成 `py`。

示範裡的事件是手寫的，不是模型跑出來的。

## 它能做什麼

**每件事都有證據。** 我最怕的是 AI 亂編我的人生。所以模型每列一件事，都要附上是根據哪幾則訊息，沒有依據的直接丟掉。每件事都能點回當年的原文：

![點開「向小魚告白」這件事，底下是當時的對話，模型引用的句子有標色](docs/images/evidence.png)

**像當年一樣翻對話。** 可以搜尋、跳到某個月，或按「隨機翻一天」。對方改暱稱的那一刻也會標出來：

![對話頁：左邊選人，右邊是聊天視窗，事件標在當時的訊息旁邊](docs/images/chat.png)

**用不同角度回想。** 時間軸可以依人、時間、重要程度，以及工作、曖昧戀愛、友誼、社團、課業來篩選，也分得清楚這是我的事、對方的事，還是別人的事。

**自己檢查模型準不準。** 隨機抽 30 件，對照原文標「對」或「錯」，會直接算出正確率。

## 用在你自己的 MSN 紀錄

### 1. 找到紀錄

當年有開「保留對話紀錄」才會有。預設位置通常是：

| 系統 | 位置 |
|---|---|
| Windows Vista、7、8 | `C:\Users\<使用者>\Documents\My Received Files\<帳號>\History` |
| Windows XP | `C:\Documents and Settings\<使用者>\My Documents\My Received Files\<帳號>\History` |

中文版的資料夾名稱會不一樣，我的就叫「記錄」。找不到的話，搜尋 `MessageLog.xsl`，紀錄就在它旁邊。

把整個資料夾複製到**這個專案以外**的地方，例如 `~/msn-data/xml`，原始檔案留著別動。

### 2. 匯入

```bash
python3 -m msn_memories inventory ~/msn-data/xml                # 先看有多少資料，只印統計數字
python3 -m msn_memories import ~/msn-data/xml ~/msn-data/my.db
```

不在台灣時區的話，兩行都加上 `--utc-offset`，例如日本是 `--utc-offset 9`。

匯入完就可以先翻對話，不必等模型：

```bash
python3 -m msn_memories dashboard ~/msn-data/my.db
```

### 3. 讓模型讀

安裝 [Ollama](https://ollama.com)，下載模型，然後開始分析：

```bash
ollama pull gemma4:26b
python3 -m msn_memories analyze ~/msn-data/my.db --models gemma4:26b
```

`gemma4:26b` 要下載十幾 GB，我用的是 32GB 記憶體的 Mac mini（M4），每段對話大約 4 秒。電腦跑不動可以換小一點的模型，但先用下面的考題試試它行不行。

- 中斷了就重跑同一行，會接著做。
- 分析到一半也能開 dashboard 看。
- 提示詞預設對話來自「台灣大學生 2010 年前後」。不是的話，用 `--who "台灣高中生 2005 年前後"` 告訴模型。

想少打幾個字，可以執行 `pip install .`，之後用 `msn-memories import …` 就好。

## 幫模型考試

換模型之前，先讓它考 22 段有標準答案的虛構對話，裡面有各種陷阱：玩笑、含蓄的曖昧、藏在閒聊裡的大事、多人對話。

```bash
python3 -m msn_memories eval --models gemma4:26b qwen3.6:35b-a3b
```

我選模型時的成績：

| | Gemma 4 26B | Qwen 3.6 35B |
|---|---|---|
| 找到重要的事 | 14/14 | 12/14 |
| 找到日常的事 | 4/4 | 2/4 |
| 閒聊沒有誤判 | 5/5 | 5/5 |
| 平均每段 | 4.3 秒 | 9.8 秒 |

這是第 2 版提示詞的成績，其中一題的標準答案訂得太窄，事後修正過；現在用的是第 3 版。考題是虛構的，只有 22 段，拿來比較模型可以，不代表它在你的對話上也這麼準。

## 怎麼做的

```mermaid
flowchart LR
    A[MSN 的 XML] -->|import| B[(SQLite)]
    B -->|analyze| C[本機模型<br/>Ollama]
    C -->|事件＋依據| B
    B -->|dashboard| D[瀏覽器]
```

格式很單純，麻煩的是細節：

- **去重**：多人對話會重複存進每個參與者的檔案，要合併成一份。
- **分段**：MSN 自己切的對話太碎，所以同一個人 12 小時內的訊息算同一段，超過 80 則再從停頓最久的地方切開。
- **認出誰是我**：紀錄裡只有暱稱，沒有帳號，而大家又很愛改暱稱。程式靠「我會出現在很多檔案裡」和「我不會跟自己對話」，一步步推出我用過的所有暱稱。
- **垃圾訊息**：當年的盜帳號連結也一起留下來了，要標記排除，不然 AI 會很認真地分析它。
- **固定格式**：模型只能照規定的 JSON 欄位回答，格式不對或引用不存在的訊息就丟掉。

整個專案只用 Python 標準函式庫，沒有任何相依套件。

| 檔案 | 做什麼 |
|---|---|
| [`inventory.py`](msn_memories/inventory.py) | 盤點 XML，只印統計數字 |
| [`importer.py`](msn_memories/importer.py) | XML 轉 SQLite、去重、分段、認人 |
| [`analyzer.py`](msn_memories/analyzer.py) | 提示詞、呼叫 Ollama、檢查並存下事件 |
| [`dashboard.py`](msn_memories/dashboard.py)、[`dashboard.html`](msn_memories/dashboard.html) | 只給本機用的網頁 |
| [`evaluate.py`](msn_memories/evaluate.py) | 有標準答案的考題 |
| [`demo.py`](msn_memories/demo.py) | 虛構的示範資料 |

跑測試：`python3 -m unittest`

## 隱私

這裡面是你的回憶，也是別人的。

- 分析程式只連本機的 Ollama，並拒絕名稱帶有 `cloud` 的模型。
- Dashboard 只聽 `127.0.0.1`，不載入任何外部資源，也會擋掉其他網站的請求。
- 盤點、匯入和分析時，畫面只印統計數字，不印對話、暱稱或檔名。
- `.gitignore` 預設排除 `*.xml` 和 `*.db`，但資料還是放在專案外面最保險。
- 資料庫沒有加密。它包含全部對話，請像保護原始紀錄一樣保護它。

這個 repo 裡沒有任何真實的對話。我開發時也照同樣的原則分工：Claude 負責寫程式，只看我挑出來的一小部分測試檔；完整的對話留在我家的電腦，它只看得到我貼給它的統計數字。

## 關於

我是 ZHAN，在 X 上是 [@fzhantw](https://x.com/fzhantw)。如果你真的還留著 MSN 紀錄，也用這個翻到了什麼，歡迎跟我說。

程式碼採 [MIT 授權](LICENSE)，歡迎拿去改。[文章](docs/article.md)的文字版權屬於我，轉載請先問我。程式由 [Claude Code](https://claude.com/claude-code) 協助完成。
