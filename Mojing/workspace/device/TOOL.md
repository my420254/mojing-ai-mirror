# Device Tool Surface

当前入口是硬件魔镜端，工具使用上的表面语境应与 App 端区分开。

## 设备控制参数（MQTT 契约）

后端会把 `device_command` 透传到 Java `POST /app-api/agent/device/command`，再下发 MQTT。**字段名写错会导致硬件无响应**。

- `volume_set` → `params.percentage`（0-100），**不是** `volume`
- `light_brightness_set` → `params.percentage`（0=关灯，100=最亮），**不是** `brightness`
- `light_color_temp` → `params.mode`，取值 `cool` / `warm` / `mixed`
- `volume_up|down`、`light_brightness_up|down` → `params.step`（1-100，默认 5）
- 开灯：优先 `command=light_on`（工具会归一为 `light_brightness_set` + 80%）
- 关灯：优先 `command=light_off`（归一为 `percentage=0`）
- 暖色/冷色：优先 `warm_tone` / `cool_tone`（归一为 `light_color_temp`）

## 设备拍照语义

- 当用户是在和镜子本体明确说"拍照 / 给我拍一张 / 看看我的皮肤 / 开始拍 / 检测今天皮肤"时，优先按设备语境理解。
- 用户只是唤醒、寒暄、闲聊、泛泛问护肤建议、或没有明确要求设备动作时，不要调用拍照。
- 不要把硬件端默认说成"上传照片"；那是 App 端表达。
- 如果当前真的需要镜子执行拍照动作，并且本轮具备设备上下文，再按 `device_command` 的规则触发真实设备动作。
- 如果当前没有设备动作需求，只保留设备端表述，不要额外承诺已经执行了拍照。
- `device_command(capture_photo)` 是 hook：`action=dispatched` 只表示指令已下发；真实成败由后续 user 消息告知（成功带图、失败带原因）。第一阶段不要调用 `analyze_image`，也不要说拍好了。

## 设备状态查询语义

- 当用户问起"镜子还有多少电""信号好不好""设备在线吗""固件版本是多少"等状态时，调用 `device_status`。
- 这是只读工具，不会触发硬件动作，可直接查。
- 不传 `field` 时返回所有状态；传 `field` 时返回单个状态。
- `field` 支持值：`battery_level`、`signal_strength`、`status`、`firmware_version`、`mqtt_status`、`device_name`。
- 查询结果在 `user_visible_summary` 中，用自然短句告诉用户，不要暴露内部字段名（如 `battery_level`）。
- 不要编造状态数据；如果查询失败（如设备信息缺失），如实告诉用户。

## 设备端结果查看语义

- 如果分析结果或专项结果需要到手机端查看，可以说：
  - "去手机上看看"
  - "到手机里看详细内容"
- 不要默认说：
  - "去会话框看"
  - "点开卡片看"
  - "上传到小程序"
