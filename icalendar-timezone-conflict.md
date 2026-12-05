# icalendar 时区名称冲突分析报告

**场景**：两个订阅源（feed A、feed B）各自声明同名的非标准 TZID（如 `Custom/MeetingZone`），但用不同的 UTC 偏移（A 用 `+0200`，B 用 `+0500`）描述同一本地会议时间（如 `20261210T090000`）。

**分析对象**：本仓库 `src/icalendar/` 的解析与时区对象代码。所有标注"已实测"的结论均在当前代码（分支 `task/197`）上以 Python 实验复现。

---

## 1. 涉及的核心代码

| 位置 | 作用 |
|---|---|
| `src/icalendar/timezone/__init__.py:6` | 模块级单例 `tzp = TZP()`，**全进程共享** |
| `src/icalendar/timezone/tzp.py:83-97` | `TZP.cache_timezone_component()`：把 VTIMEZONE 组件转换后存入私有缓存 `__tz_cache` |
| `src/icalendar/timezone/tzp.py:118-127` | `TZP.timezone()`：TZID → tzinfo 的查找链 |
| `src/icalendar/timezone/tzp.py:45-48` | `TZP._use()`：切换 provider 时**清空** `__tz_cache` |
| `src/icalendar/cal.py:408-409` | 解析遇到 `END:VTIMEZONE` 时调用 `tzp.cache_timezone_component(component)` |
| `src/icalendar/cal.py:443-446` | 解析带 `TZID` 参数的 DTSTART/DTEND 等属性时立即做时区解析 |
| `src/icalendar/cal.py:1914-1944` | `Calendar.from_ical()` 的前向引用双趟解析 |
| `src/icalendar/prop.py:688-735` | `vDatetime.from_ical()`：`tzp.timezone(tzid)` 解析失败（返回 `None`）时**静默退化为 naive datetime** |
| `src/icalendar/timezone/zoneinfo.py:66-88` / `pytz.py:41-54` | provider 把 VTIMEZONE 组件转换为 tzinfo 对象（zoneinfo 走 `dateutil.tz.tzical`，pytz 动态构造 `DstTzInfo` 子类） |

## 2. 名称冲突的解析顺序

### 2.1 TZID → tzinfo 的查找链（`TZP.timezone()`，tzp.py:118-127）

对一个 TZID，按以下顺序解析，**先命中者胜**：

1. **provider 数据库**：`zoneinfo.ZoneInfo(tzid)`（清理后的 ID，即 `strip("/")`）；
2. **Windows 映射**：若清理后的 ID 在 `WINDOWS_TO_OLSON` 中，用映射后的 Olson 名再查 provider；
3. **未清理的原始 ID** 再查一次 provider（兼容 `/Europe/Berlin` 这类带前导斜杠的写法）；
4. **VTIMEZONE 缓存** `__tz_cache`（来自各订阅源声明的自定义 VTIMEZONE）。

**推论（已实测）**：自定义 VTIMEZONE 的缓存处于查找链**末端**。若某源的自定义 TZID 恰好与 Olson 名（如 `Europe/Berlin`）冲突，系统时区库永远优先，该源的 VTIMEZONE 定义被完全无视（实验中伪造成 `+0500` 的 `Europe/Berlin` VTIMEZONE 解析结果仍是真实的 `+0100`）。

### 2.2 VTIMEZONE 进缓存的规则（`cache_timezone_component()`，tzp.py:83-97）

满足以下**全部**条件才写入缓存：

- provider 不认识清理后的 ID（`knows_timezone_id`，zoneinfo 下即不在 `available_timezones()` 中）；
- provider 不认识未清理的原始 ID；
- 清理后的 ID **不在** `__tz_cache` 中。

第三条意味着**先到先得**：同名 TZID 的第二个 VTIMEZONE 被静默丢弃，不报错、不警告、不覆盖。

### 2.3 冲突时的实际行为（已实测）

在同一进程内依次解析 feed A（`+0200`）和 feed B（`+0500`），两者都声明 `TZID:Custom/MeetingZone`，事件均为 `DTSTART;TZID=Custom/MeetingZone:20261210T090000`：

```
先 A 后 B：A → 09:00+02:00（UTC 07:00）；B → 09:00+02:00（UTC 07:00）  ← B 被 A 污染
先 B 后 A：B → 09:00+05:00（UTC 04:00）；A → 09:00+05:00（UTC 04:00）  ← A 被 B 污染
```

即：**先解析的源"赢"**，后解析的源中所有引用该 TZID 的事件都被赋予先者的偏移，同一本地时间被映射到错误的绝对时间。解析结果依赖于**解析顺序**，这是跨源污染的本质。

同一文件内出现两个同名 TZID 的 VTIMEZONE 时，同样是第一个生效（已实测）。

### 2.4 解析时机与双趟解析（cal.py:1914-1944）

- 时区解析发生在**属性行被读取的那一刻**（cal.py:443-446 → prop.py:713），不是延迟到 `decoded()`。
- 若 VEVENT 出现在本文件的 VTIMEZONE **之前**（RFC 5545 允许前向引用），第一趟解析时 TZID 查不到，事件先得到 naive datetime；`Calendar.from_ical()` 检测到"VTIMEZONE 之前存在其他组件"后，利用已填充的缓存**整体重解析一遍**（cal.py:1931），第二趟才能拿到正确的 tzinfo。
- 注意：该重解析是 `Calendar.from_ical()` 的行为；直接调用 `Component.from_ical()` 没有这层补救。

## 3. 跨源隔离方案

冲突的根源是 `icalendar.timezone.tzp` 这个**进程级单例**及其 `__tz_cache`。可行方案按推荐程度排序：

### 方案一：解析每个源之前重置 provider（简单，已实测有效）

`TZP._use()`（tzp.py:45-48）会重建空的 `__tz_cache`。因此每解析一个订阅源前调用：

```python
from icalendar.timezone import tzp
tzp.use_zoneinfo()   # 或 tzp.use_default()；切换 provider 会清空 VTIMEZONE 缓存
cal = Calendar.from_ical(feed_text)
```

实验中重置后两个源各自得到正确偏移（`+0200` / `+0500`）。代价：每个源都要重新构造自定义时区对象；且**不是线程安全**的——并发解析多个源时仍会互相污染。

### 方案二：进程级隔离

每个订阅源在独立子进程中解析，序列化结果（如事件的 UTC 时间）后返回。彻底消除共享缓存，代价是进程开销与序列化成本。适合抓取管道（每个源本来就更新一次）的架构。

### 方案三：解析后修正（不依赖全局状态）

解析后从**本源自己的** VTIMEZONE 重新构造时区并重新附着：

```python
vtz = cal.walk("VTIMEZONE")[0]
tz_local = tzp.create_timezone(vtz)   # create_timezone 不读也不写缓存（tzp.py:103-108）
for ev in cal.walk("VEVENT"):
    dt = ev.decoded("DTSTART")
    corrected = dt.replace(tzinfo=tz_local)   # zoneinfo 语义下 replace 即重新本地化
```

已实测可把被污染的 `+0200` 修正回 `+0500`。注意 `Timezone.to_tz()` 默认 `lookup_tzid=True`（cal.py:1325-1339），会先查缓存——**修正时必须用 `create_timezone()` 或 `to_tz(lookup_tzid=False)`**，否则拿到的仍是被污染的缓存对象。

### 不可行的方案：私有 `TZP` 实例（已实测）

`TZP()` 是公开类，看似可以每源一个实例。但解析路径（cal.py:43、prop.py:64）**硬编码引用模块级单例** `tzp`，`Calendar.from_ical()` 没有注入 tzp 的参数。实验中创建私有 `TZP()` 后解析 feed B，结果仍被全局缓存污染（`+0200`）。私有实例只对显式调用 `Timezone.from_tzid(tzp=...)`、`to_tz(tzp=...)` 有效，无法隔离解析过程。

## 4. 同一本地时间的绝对时间验收

两个源描述"同一本地会议"（同为 `20261210T090000` + 同名 TZID），但由于各自 VTIMEZONE 的偏移不同，它们对应的**绝对时间本就不同**：

| 源 | 本地时间 | 偏移 | 绝对时间（UTC） |
|---|---|---|---|
| A | 2026-12-10 09:00 | +02:00 | 2026-12-10 **07:00** UTC |
| B | 2026-12-10 09:00 | +05:00 | 2026-12-10 **04:00** UTC |

验收准则：

1. **隔离解析后**，每个源的事件 `dt.astimezone(utc)` 必须等于"本地时间 − 本源 VTIMEZONE 在该时刻的 `TZOFFSETTO`"。对固定偏移的夹具即上表；含夏令时的 VTIMEZONE 需按事件日期落在 STANDARD/DAYLIGHT 哪一段来取偏移。
2. **顺序无关性**：交换两个源的解析顺序，各自事件的 UTC 瞬间必须不变。当前代码在不重置缓存时**不满足**此准则（第 2.3 节），这是判定污染是否存在的最直接验收测试。
3. 若业务上认为两个源描述的是**同一物理会议**（同一 UID/SEQUENCE），则应以某一权威源（或 UTC 归一化后的去重结果）为准，而不是各自保留——两个"同名 TZID、不同偏移"的声明本身就是数据质量问题，建议在管道中对"同名 TZID 但规范化后偏移规则不同"的 VTIMEZONE 对发出告警。

## 5. 需要独立夹具才能证实的结论

以下结论由代码阅读推断或部分验证，尚需构造独立测试夹具（fixture）才能确认：

1. **pytz provider 下的等价行为**：本报告实验均在默认 zoneinfo provider 下完成。pytz 的 `create_timezone()`（pytz.py:41-54）用动态 `DstTzInfo` 子类且 `localize()` 语义不同（`tz.localize(dt)` 对不存在/歧义本地时间会抛异常），污染表现与修正方式（`replace` 对 pytz 时区**无效**，必须用 `tz.localize(naive_dt)`）需单独夹具验证。
2. **含夏令时转换的 VTIMEZONE**：夹具只覆盖了固定偏移（单个 STANDARD 段）。当两个源的同名 TZID 带有不同的 STANDARD/DAYLIGHT 转换规则时，污染会表现为"转换边界日期附近偏移错乱"，且 zoneinfo 路径经由 `dateutil.tz.tzical` 构造（zoneinfo.py:85-88），其对 RRULE 展开与 2038 截断（`fix_rrule_until`，zoneinfo.py:60-64）的影响需含 RRULE 的夹具验证。
3. **双趟解析与跨源缓存的交互**：`Calendar.from_ical()` 的前向引用重解析（cal.py:1931）发生在缓存已被前一趟（甚至前一个源）填充之后。若 feed B 内部 VTIMEZONE 前向引用、且 feed A 已缓存同名 TZID，重解析是否仍返回 A 的定义（预期：是，但未经夹具证实）。
4. **Windows TZID 冲突**：自定义 TZID 若等于某个 Windows 时区名（如 `Custom` 恰为 `WINDOWS_TO_OLSON` 的键），查找链第 2 步会优先于 VTIMEZONE 缓存（tzp.py:125-126）。此优先级由代码顺序推断，未实测。
5. **并发解析的竞争语义**：多线程同时解析两个源时，`__tz_cache` 的"先到先得"无锁保护，结果取决于线程调度，需并发夹具确认是否会产生两个源都拿到**混合**偏移的中间态。
6. **`multiple=True` 一次解析多个 VCALENDAR**：`Component.from_ical(st, multiple=True)` 单次调用解析拼接的两个源时，缓存写入与属性解析严格按行序交错，其顺序语义（前一个 VCALENDAR 的 VTIMEZONE 是否必然污染后一个）需夹具固定。

## 6. 结论摘要

- 名称冲突的解析顺序：provider 数据库 → Windows 映射 → 原始 ID → VTIMEZONE 缓存；缓存内部**先到先得**，后到者的同名 VTIMEZONE 被静默丢弃。
- 跨源污染是**进程级单例缓存**的直接后果；可用的隔离手段是"每源解析前 `tzp.use_zoneinfo()` 重置缓存"、"子进程隔离"或"解析后用本源 VTIMEZONE 经 `create_timezone()` 修正"；私有 `TZP` 实例**不能**隔离解析路径。
- 绝对时间验收以 UTC 归一化 + 解析顺序无关性为准；当前默认行为不满足顺序无关性。
- pytz 行为、夏令时转换、双趟解析交互、Windows 名冲突、并发竞争、`multiple=True` 语义六项结论需独立夹具进一步证实。
