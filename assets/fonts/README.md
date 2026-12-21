# 字体资源目录(Week 4 占位)

Week 4 节点 14/16 会引用本目录的字体文件,但**实际字体文件由运维提供**。

## 缺失影响

- `assets/fonts/SourceHanSansCN-Bold.otf`(中文标题字体)— 缺失时节点 14/16 自动回退到系统字体(`msyhbd.ttc` / `simhei.ttf`)
- `assets/fonts/Roboto-Bold.ttf`(英文字幕字体)— 缺失时同上回退

Week 4 联调不依赖本目录的实际字体文件;生产部署前由运维补齐即可。

## 第17期阶段 3:本目录 ≠ 剪映客户端字体资源

`node_08_add_subtitles._font_file_available()` 只检查**本项目**的
`assets/fonts/` 有没有同名文件;它不代表剪映客户端已下载对应 resource ID。
剪映草稿的 `content.styles[0].font` 用的是 SDK `FontType` 的 resource ID,
需要客户端本地/云端资源可用才能正常渲染。三者不可互相替代:

| 层次 | 判断依据 | 能证明什么 |
|---|---|---|
| 项目本地文件 | `assets/fonts/<name>` | 仅项目自带字体文件存在 |
| SDK 元数据 | `FontType.<member>.value.resource_id` | 存在一条元数据(不等于可渲染) |
| 客户端资源 | 实机证据 manifest + 缓存文件 SHA-256 | 本机剪映确实有该资源 |

### 实机采样与证据 manifest(操作员执行)

1. 在目标剪映版本(记录版本号)的 UI 中手动下载目标字体并预览确认可用;
2. 关闭客户端,定位该字体实际落盘的资源文件/目录(目录结构**不可**照搬
   `Cache/effect`,须以本机实测为准);
3. 记录 resource ID、相对路径与文件 SHA-256,生成证据 manifest,例如:

```json
{
  "schema_version": 1,
  "client_version": "5.9.0.11632",
  "sampled_at": "2026-12-21T00:00:00",
  "resources": {
    "7265596643066516029": {
      "member": "SourceHanSansCN_Bold",
      "path": "<相对 JIANYING_FONT_CACHE_ROOT 的路径>",
      "sha256": "<64 位小写 hex>",
      "verified_at": "2026-12-21T00:00:00"
    }
  }
}
```

4. 设置 `JIANYING_FONT_CACHE_ROOT`(资源目录)与 `JIANYING_FONT_CACHE_MANIFEST`
   (上面 JSON 的路径),确认 `TEXT_STYLE_FONT_ENABLED=1` 后**重启生产进程**
   (`config.py` 在 import 时读取环境变量)。
5. 只有 `jianying_sdk.font_cache.font_resource_status()` 返回 `verified` 时,
   消费层与编译期才会挂载字体;任何
   `sdk_enum_missing` / `font_not_allowlisted` / `client_resource_missing` /
   `cache_verification_stale` 都会 fail-closed 并写明确日志,字幕本身不受影响。

英文字体 `Roboto-Bold.ttf` 在当前 SDK `FontType` 中无对应成员;候选
`Poppins_Bold` / `Jellee_Bold` 只证明「枚举存在」,未完成字形、剪映 UI 预览
与缓存证据验证前不得映射启用。
