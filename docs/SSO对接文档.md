# 外部跳转登录（SSO）对接文档

> 适用：学情中心 v1.4.4
> 目标：教学平台点击一个链接，学生在已经登录教学平台的情况下直接进入本平台，无需再输学号密码。

---

## 1. 接口

```
GET http://<平台IP>:8000/sso/login
    ?sid=<7位学号>
    &name=<学生姓名，URL 编码>
    &ts=<unix 秒级时间戳>
    &nonce=<32 位随机串>
    &sign=<HMAC_SHA256 十六进制小写>
```

示例：

```
http://192.168.1.10:8000/sso/login?sid=2023001&name=%E5%BC%A0%E4%B8%89&ts=1764230400&nonce=9f2c1d7a4b6e8c0d5a3f2b1e9c8d7a6b&sign=1c9f...（64 位）
```

## 2. 签名算法（必须由外部系统**服务端**计算）

```
待签串 = "sid=" + sid + "&name=" + name + "&ts=" + ts + "&nonce=" + nonce
sign   = hex( HMAC_SHA256( key = sso_secret, msg = 待签串 ) )
```

- `name`、`sid` 用**原始值**参与签名，不是 URL 编码后的值；URL 里再编码。
- 十六进制小写，64 位。
- 平台同时兼容「按 key 字典序拼接」的写法（`name&nonce&sid&ts`），便于不同语言的既有实现；推荐按上面的模板顺序。
- `sso_secret` 在教师端「设置」页可查看，也可在 `config.ini` 的 `sso_secret` 配置（修改后重启）。

> 为什么不能在前端签名？平台部署为 **HTTP 内网**，浏览器 `crypto.subtle` 在非安全上下文不可用，所以签名必须在服务端完成，密钥也只应保存在服务端。

## 3. 校验规则与错误码

平台按以下顺序校验，任一失败都会记入「外部登录日志」并返回中文错误页：

| 顺序 | 检查 | 失败错误码 | 页面提示 |
|---|---|---|---|
| 1 | 功能开关 `sso_enabled` | `SSO_DISABLED` | 外部登录已停用 |
| 2 | 参数齐全 | `BAD_PARAM` | 登录参数不完整 |
| 3 | `ts` 与服务器时间差 ≤ 300 秒 | `EXPIRED` | 登录链接已过期 |
| 4 | `sign` 正确（常量时间比较） | `BAD_SIGN` | 登录校验失败 |
| 5 | `nonce` 未被使用过（唯一约束，用后即焚） | `REPLAY` | 登录链接已使用 |
| 6 | 学号在名单中 | `UNKNOWN_SID` | 学号不在名单，请联系教师 |
| 7 | 账号未被停用 | `DISABLED` | 账号已停用，请联系教师 |

其他行为：

- **姓名与名单不一致** → 以学号为准**放行**，并在日志里记「姓名不一致」明细。
- 首次登录（`must_change_pw=1`）仍会跳强制改密页。
- 平台会为通过的 `nonce` 建唯一记录，24 小时后自动清理。

## 4. 服务端示例

### Python

```python
import hashlib, hmac, secrets, time
from urllib.parse import urlencode

SECRET = "<与平台一致的 sso_secret>"
BASE_URL = "http://192.168.1.10:8000"

def build_sso_url(sid: str, name: str) -> str:
    ts = str(int(time.time()))
    nonce = secrets.token_hex(16)          # 32 位
    msg = f"sid={sid}&name={name}&ts={ts}&nonce={nonce}"
    sign = hmac.new(SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()
    return f"{BASE_URL}/sso/login?" + urlencode(
        {"sid": sid, "name": name, "ts": ts, "nonce": nonce, "sign": sign}
    )
```

### Java

```java
String ts = String.valueOf(Instant.now().getEpochSecond());
byte[] rnd = new byte[16];
new SecureRandom().nextBytes(rnd);
StringBuilder nonce = new StringBuilder();
for (byte b : rnd) nonce.append(String.format("%02x", b));

String msg = "sid=" + sid + "&name=" + name + "&ts=" + ts + "&nonce=" + nonce;
Mac mac = Mac.getInstance("HmacSHA256");
mac.init(new SecretKeySpec(SECRET.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
StringBuilder sign = new StringBuilder();
for (byte b : mac.doFinal(msg.getBytes(StandardCharsets.UTF_8))) {
    sign.append(String.format("%02x", b));
}
String url = BASE + "/sso/login?sid=" + sid
           + "&name=" + URLEncoder.encode(name, "UTF-8")
           + "&ts=" + ts + "&nonce=" + nonce + "&sign=" + sign;
```

### PHP

```php
$ts    = (string)time();
$nonce = bin2hex(random_bytes(16));
$msg   = "sid={$sid}&name={$name}&ts={$ts}&nonce={$nonce}";
$sign  = hash_hmac('sha256', $msg, $secret);

$url = $baseUrl . '/sso/login?' . http_build_query([
    'sid' => $sid, 'name' => $name, 'ts' => $ts, 'nonce' => $nonce, 'sign' => $sign,
]);
header('Location: ' . $url);
```

### 本地快速验证

```bat
python scripts\sign_example.py 2023001 张三
```

会打印一条 **5 分钟内可用、只能用一次** 的完整链接，以及上面三段示例代码。

## 5. 对接检查清单

- [ ] `sso_secret` 两端一致（注意首尾空格、换行）
- [ ] 服务器与本平台时间同步（NTP），否则会 `EXPIRED`
- [ ] `nonce` 每次请求都重新生成（不要复用，也不要用固定值）
- [ ] 姓名做了 URL 编码，签名用的是编码前的原始值
- [ ] 学号是 7 位且在名单中、已启用
- [ ] 平板浏览器直接跳转（不是在新标签里用 JS 拼链接）
- [ ] 平台「功能管控 → 外部跳转登录」为开启状态

## 6. 排错

1. 打开「外部登录日志」按学号/时间查错误码。
2. `BAD_SIGN`：90% 是密钥不一致，或签名用了 URL 编码后的 `name`。
3. `EXPIRED`：教学平台服务器时间漂移，或链接被缓存后过期。
4. `REPLAY`：同一链接被点击两次，或页面被浏览器预取后又点了一次——请每次点击都生成新链接。
5. `UNKNOWN_SID`：名单没导入，或学号位数不对（如 Excel 里被截成 6 位）。
