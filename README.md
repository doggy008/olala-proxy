# Olala Proxy

当前版本：`0.1.0`

Olala Proxy 是一个带桌面控制窗口的 Ollama 安全代理。它默认把局域网访问转发到本机 Ollama：

- 代理监听：自动选择局域网 IP 的 `11434`
- 上游 Ollama：`http://127.0.0.1:11434`
- 本机访问免认证
- 局域网访问需要 `Authorization: Bearer <api_key>`
- 内置监控页：`http://<lan-ip>:11434/_monitor`

## 开发运行

安装依赖：

```bash
python3 -m pip install -r requirements.txt
```

启动桌面控制窗口：

```bash
python3 gui.py
```

也可以只启动 Web 服务：

```bash
uvicorn main:app --host 127.0.0.1 --port 8088
```

## 配置文件

软件启动时会读取同目录的 `config.toml`。如果文件不存在，会自动创建默认配置：

```toml
[proxy]
listen_host = "auto_lan"
listen_port = 11434
olala_base_url = "http://127.0.0.1:11434"
sqlite_path = "data/proxy.db"
request_preview_limit = 1048576
app_title = "Olala Proxy Monitor"
api_keys = ["sk-olala-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"]
auth_enabled = true
local_bypass = true
```

首次创建配置时，`api_keys` 会自动生成一个 `sk-olala-` 开头的随机 key。你也可以手动替换：

```toml
api_keys = ["your-secret-key"]
```

客户端请求示例：

```bash
curl http://192.168.1.20:11434/api/tags \
  -H "Authorization: Bearer your-secret-key"
```

如果自动选择的局域网 IP 不符合预期，可以手动设置：

```toml
listen_host = "192.168.1.20"
```

如果只想做转发和监控，不启用访问认证，可以在桌面窗口取消勾选 `Enable authentication`，或直接修改配置：

```toml
auth_enabled = false
```

## 桌面窗口

启动 `python3 gui.py` 或打包后的程序后，窗口会自动启动 proxy 服务，并显示：

- 当前监听地址
- 上游 Ollama 地址
- 监控页地址
- 配置文件路径

按钮：

- `Start Proxy`：启动服务，并重新读取配置文件
- `Stop Proxy`：停止服务
- `Open Monitor`：打开监控页

软件启动后会在后台读取 GitHub 上的版本号。如果 GitHub 中的版本号和当前软件版本不一致，窗口顶部会提示升级。

版本号维护位置：

```python
app/__init__.py
```

## 打包

构建当前平台的单文件桌面程序：

```bash
pyinstaller olala-proxy.spec
```

产物位于：

```text
dist/olala-proxy
```

首次运行时，程序会在可执行文件同目录创建 `config.toml` 和 `data/proxy.db`。

## 监控接口

- `/_monitor`: 监控页面
- `/_monitor/api/requests`: 请求列表
- `/_monitor/api/requests/{id}`: 请求详情
- `/_monitor/api/stats`: 聚合统计
- `/_monitor/healthz`: 健康检查

监控页面可以直接打开；远程浏览器访问监控数据时，需要在页面顶部输入 API Key。
如果关闭认证，监控页和代理接口都不再要求 API Key，只记录经过代理的请求。

## 交流反馈

如有建议和评论，请微信扫码告诉我，一起交流！

![微信交流二维码](res/wechat.jpg)
