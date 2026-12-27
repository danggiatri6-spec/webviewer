# media — 地块音频 / 媒体流扩展（重构版 0.2.0）

对应 Second Life / Firestorm 的 `llaudio`（LLAudioEngine / LLStreamingAudio）、`llparcel` 的 `getMusicURL()`（地块音乐流）与 `llprimitive/llmediaentry.h`（Media-on-a-Prim：current/home URL、auto play/loop/scale/zoom、controls=standard|mini）。

## 目录结构

```
extensions/media/
├── manifest.json         # id=media, autostart=false
├── main.py               # 薄入口
├── wv_media/
│   ├── model.py          # MediaStream（校验+序列化）、PlaybackState（按 started_at 实时算 elapsedSec）
│   ├── seed.py           # 3 条流（2 parcel_audio + 1 media_on_prim）、当前播放 s-001 已播 42s
│   ├── store.py          # SQLite media.sqlite3（streams / playback 单行）
│   ├── service.py        # 业务层（可注入 clock，便于单测时间推进）
│   └── api.py            # HTTP 路由
└── tests/test_media.py   # 11 个单测（含 FakeClock 验证 elapsedSec 递增与重启续播）
```

## HTTP API

| 方法与路径 | 说明 |
| --- | --- |
| `GET /health`、`GET /summary` | summary 为 `3 条媒体流 · 正在播放「潮声电台 · Lo-fi」`；未播放时 `当前未播放`；另含 `streams/parcelStreams/mediaEntries/playing/nowPlaying` |
| `GET /streams?kind=&parcel=&q=` | 流目录；每条带 `active` 标记；`media_on_prim` 才输出 `homeUrl/width/height/autoScale/autoZoom` |
| `GET /streams/<stream_id>` | 流详情；激活流附带 `playing` 与实时 `elapsedSec` |
| `GET /now-playing` | `{streamId,title,playing,elapsedSec,muted,volume,stream}`；`elapsedSec = elapsed_base + (now - started_at)`，重启服务后继续累计 |

错误：`404 unknown_stream`，非 GET `405 method_not_allowed`。

## 数据

`$WV_EXT_DATA_DIR/media.sqlite3`（宿主注入 `ext-data/media`），首次启动播种 `streams` 与 `playback`，重启不重复写入。

## 测试

```bash
python3 extensions/media/tests/test_media.py        # 11 tests, OK
```