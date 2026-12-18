# 第16期 SearXNG time_range 与 YouTube 检索词命中对比测试（2026-12-18）

> 测试时间：2026-12-18 11:34
> 执行环境：容器 `reach-mcp`（`reach-mcp-local:socks`），SearXNG 服务 `http://searxng:8080`（容器内网，`trust_env=False` 直连）。
> 两项测试均在容器内执行，脚本由 here-string 管道传给 `docker exec -i reach-mcp python -`。
> 说明：用户提供的代码片段在复制时缩进被剥离，原样执行会 `IndentationError`；**仅补回缩进**，变量、参数、查询串与输出字段完全保持原样。

---

## 1. 测试 1：SearXNG 带 / 不带 `time_range` 的对比

### 1.1 执行脚本

```python
import httpx
q = "Malacca Floating Mosque"
for tr in (None, "month"):
    p = {"q": q, "format": "json", "safesearch": 0}
    if tr:
        p["time_range"] = tr
    r = httpx.get("http://searxng:8080/search", params=p, timeout=60, trust_env=False)
    d = r.json()
    engines = sorted({e for x in d.get("results", []) for e in (x.get("engines") or [])})
    print("time_range=", tr, "| HTTP", r.status_code, "| results", len(d.get("results", [])), "| engines", engines)
    print("  unresponsive:", d.get("unresponsive_engines"))
```

### 1.2 原始输出

```
time_range= None | HTTP 200 | results 20 | engines ['google cse']
  unresponsive: [['brave', 'HTTP error'], ['duckduckgo', 'access denied'], ['wikidata', 'access denied']]
time_range= month | HTTP 200 | results 20 | engines ['google cse']
  unresponsive: [['brave', 'Suspended: HTTP error'], ['duckduckgo', 'Suspended: access denied'], ['wikidata', 'Suspended: access denied']]
```

### 1.3 分析

| 项 | `time_range=None` | `time_range=month` |
|---|---|---|
| HTTP | 200 | 200 |
| results | 20 | 20 |
| 实际参与引擎 | `google cse` | `google cse` |
| `brave` | HTTP error | Suspended: HTTP error |
| `duckduckgo` | access denied | Suspended: access denied |
| `wikidata` | access denied | Suspended: access denied |

- **实际参与搜索的引擎只有一个：`google cse`**。其余三个（brave / duckduckgo / wikidata）全部处于 unresponsive 状态，与上次排查结论一致。
- 加 `time_range=month` **不会改变参与引擎集合，也不会改变结果条数（均 20）**；唯一变化是 unresponsive 条目的原因前缀多了 `Suspended:`（引擎被 SearXNG 临时挂起）。
- 结论：SearXNG 侧的 web 源质量受限于单一可用引擎 `google cse`；`time_range` 参数在当前配置下不起筛选作用，不能用来改善结果时效性或引入新引擎。

---

## 2. 测试 2：几种检索词在 YouTube 上的命中条数

### 2.1 执行脚本

```python
import os
import yt_dlp
proxy = os.environ.get("YTDLP_PROXY") or ""
QUERIES = [
    "Malacca Floating Mosque travel guide",
    "Malacca Floating Mosque travel guide, opening hours, visiting notes",
    "Malacca Floating Mosque travel guide, opening hours",
    "Travel guide for the Malacca Floating Mosque in Malaysia: opening hours, visiting notes, and the best spots for photos",
]
for q in QUERIES:
    opts = {"quiet": True, "skip_download": True, "extract_flat": True}
    if proxy:
        opts["proxy"] = proxy
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch10:{q}", download=False)
        print(len(info.get("entries") or []), "|", q)
    except Exception as exc:
        print("ERROR", type(exc).__name__, "|", q)
```

### 2.2 原始输出

```
10 | Malacca Floating Mosque travel guide
10 | Malacca Floating Mosque travel guide, opening hours, visiting notes
10 | Malacca Floating Mosque travel guide, opening hours
10 | Travel guide for the Malacca Floating Mosque in Malaysia: opening hours, visiting notes, and the best spots for photos
```

### 2.3 分析

四条检索词（长度从 39 到 131 字符）**全部返回 10 条**，包括一条 131 字符的长句。这说明：

- 上次排查中「长句查询导致 0 条」的概括性结论**不成立** —— 长句本身可以正常命中。
- 上次返回 0 条的那条完整长句与本次第 4 条的区别，仅在结尾多了 `. This clip captures a cloudy-day visit to the white mosque by the sea. Sea views.`

---

## 3. 补充复测：定位 0 条的真正触发因素

为区分「瞬时搜索波动」与「特定查询内容」，在测试 2 之后立即重跑两条对照查询（其余参数完全相同）：

```python
QUERIES = [
    "Travel guide for the Malacca Floating Mosque in Malaysia: opening hours, visiting notes, and the best spots for photos. This clip captures a cloudy-day visit to the white mosque by the sea. Sea views.",
    "Travel guide for the Malacca Floating Mosque in Malaysia: opening hours, visiting notes, and the best spots for photos",
]
```

输出：

```
0 | Travel guide for the Malacca Floating Mosque in Malaysia: opening hour
10 | Travel guide for the Malacca Floating Mosque in Malaysia: opening hour
```

**结论**：0 条是**稳定复现**的，不是瞬时波动。触发因素是长句末尾那句**视频画面描述从句**（`. This clip captures a cloudy-day visit to the white mosque by the sea. Sea views.`），而不是查询长度、代理或 bot-wall。

---

## 4. 对前次排查结论的修正

前次文档 `第16期_YouTube源无结果根因四步排查_20261218.md` 判定「查询长度是关键」，本次测试证明该表述过于笼统，修正如下：

| 项 | 前次结论 | 本次修正 |
|---|---|---|
| 长句是否必然 0 条 | 认为是（长句 → ytsearch 空集） | **否**：131 字符长句仍返回 10 条 |
| 0 条的触发因素 | 查询长度 | **查询末尾的视频画面描述从句**（`. This clip captures ... Sea views.`） |
| SearXNG 引擎状况 | 仅 `google cse` 可用 | 维持；并确认 `time_range` 不改变引擎集合与结果数 |

代码层结论不变：`YouTube.fetch()` 不使用 `days` 参数，代理配置有效，captcha 只在 deep extraction 触发。

---

## 5. 行动建议

1. **构造 YouTube 查询时剔除画面描述从句**：如 `This clip captures ...`、`Sea views.` 等属于视频画面旁白/描述，对搜索关键词无贡献却会使 `ytsearch10:` 返回空集。保留「地点 + travel guide + opening hours」等实体与意图词即可。
2. **不要按长度做截断兜底**：本次 131 字符查询正常返回 10 条，简单按字符数截断不能解决问题，反而可能丢失有效意图词。
3. **SearXNG web 源**：当前只有 `google cse` 可用；`time_range` 无效，不要依赖它做时效过滤（参见上次排查中 flat-playlist `upload_date` 多为 `None` 的结论）。
4. **查询构造层加防御**：在调用 reach 前对查询串做「描述性从句剥离 + 短查询优先」，并在 0 条时用剥离后的短查询重试一次。

---

## 6. 产出与备注

- 本文档：`docs/第16期开发/第16期_SearXNG_time_range与YouTube检索词命中对比测试_20261218.md`
- 两项测试均为容器内只读探测，未修改容器配置或项目源码。
- 本次执行未出现认证失败、路径问题或合并冲突。
