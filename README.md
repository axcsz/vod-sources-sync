# vod-sources-sync

暮影在线导入源配置同步仓库。

源列表维护在 `sources.json`，暮影「片源 → 在线导入」填这个地址即可拉取：

```text
https://raw.githubusercontent.com/axcsz/vod-sources-sync/main/sources.json
```

## 格式

顶层是数组，每条只要名字和地址：

```json
[
  { "name": "备用源1", "api": "https://example.com/api.php/provide/vod" },
  { "name": "备用源2", "api": "https://example.org/api.php/provide/vod", "enabled": false }
]
```

- `name`：显示名称
- `api`：源接口地址（苹果 CMS 采集协议）
- `enabled`：可选，不写默认启用；写 `false` 导入后为停用状态，适合备用源

改完 `sources.json` 推送后，暮影里点「更新源配置」即可同步。
