# 健康与消费账本

在本机记录饮食支出、运动、睡眠和身体状态，查看历史趋势与积分账本。账本使用 SQLite，浏览器界面绑定本机回环地址。

## 安装与运行

需要 Python 3.11 或更新版本。在项目目录中运行：

```powershell
python -m pip install ".[desktop]"
health-ledger --database .\data\health_ledger.sqlite
```

只使用浏览器时，运行 `python -m pip install .`，然后使用 `health-ledger --browser`。指定 `--database` 可打开已有账本。同一数据库也可由工作站的账本模块打开。
