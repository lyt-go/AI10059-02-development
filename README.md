# 智能客服意图分类训练系统

对客服对话进行意图标注和分类模型训练，标注员标注用户意图和槽位信息，训练模型后上线实时意图分类服务，经运营复核后持续优化模型效果。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   ├── public/report/        首屏核算报告页与录制探针
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   ├── app/first_screen_feature.py  首屏核算报告与取件入口
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 对话源管理 | `conversation_source` | 对话来源 | 来源名称、接入渠道、数据格式 |
| 意图分类 | `intent_taxonomy` | 意图类别 | 类别编码、意图名称、父级类别 |
| 槽位定义 | `slot_define` | 槽位模板 | 槽位名称、槽位类型、取值约束 |
| 标注任务 | `annotation_task` | 标注批次 | 批次名称、对话数量、标注指南 |
| 标注审核 | `annotation_audit` | 审核复核记录 | 审核对象、审核人、合格率 |
| 训练语料 | `training_corpus` | 训练样本 | 样本ID、对话摘要、意图标签 |
| 模型注册 | `model_registry` | 模型版本 | 版本号、模型架构、训练数据量 |
| 训练管道 | `training_pipeline` | 训练任务 | 任务名称、模型类型、训练样本量 |
| 模型评估 | `model_evaluation` | 评估报告 | 评估模型、测试集、准确率 |
| 意图服务 | `intent_service` | 识别请求 | 请求编号、原始对话、识别结果 |
| 服务复核 | `service_review` | 复核复核记录 | 复核编号、关联请求、机识结果 |
| 反馈闭环 | `feedback_loop` | 反馈记录 | 请求编号、原始识别、用户反馈 |
| 意图看板 | `intent_dashboard` | 监控面板 | 看板名称、意图分类、识别量 |
| 规则配置 | `rule_config` | 业务规则 | 规则名称、适用意图、触发条件 |
| 告警通知 | `alert_notify` | 告警记录 | 告警级别、关联意图、告警内容 |
| 数据报告 | `data_report` | 分析报告 | 报告名称、覆盖周期、意图分布 |
| AB测试 | `model_ab_test` | 测试方案 | 方案名称、对照组模型、实验组模型 |
| 语料导出 | `corpus_export` | 导出任务 | 任务名称、导出范围、数据格式 |
| 系统设置 | `system_settings` | 系统参数 | 参数名称、参数值、参数说明 |
| 数据清理 | `data_cleanup` | 清理任务 | 任务名称、清理类型、数据范围 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 工作台使用

分类器在本机用带标签的反馈样本构建 TF-IDF 向量，按余弦相似度寻找邻近样本。样本不足或类别分数接近时转人工复核，复核记录会进入后续预测。无需模型密钥。

## 首屏字节核算报告与取件入口

发布侧核对首屏字节的独立功能，页面在 `http://127.0.0.1:5173/report/index.html`（分类台页头有入口）。

- 录制按“一次导航”归集网络事件：首页跳分类台这类跨文档跳转，旧文档发起的请求（含未交回采样）留在原导航，最终文档所需资源进入新导航，坐席操作后才加载的内容单独归类、不计入首屏合计。
- 响应体大小是压缩前磁盘大小，只作对照；合计与额度只认实际传输量。报告每个总数都能在“逐项核对”里对回同轮网络记录，导出 CSV 的导航编号与明细一致。
- 页面探针 `frontend/public/report/recorder.js` 挂在首页与分类台：开始录制后实际走一遍跳转即可入账；传输中断的批次留在本机，恢复后重发，服务端按事件编号去重，只记一次。
- 内置三轮核对路径：冷启动（首页→分类台，两次导航合计 52359 字节）、同标签再次进入（静态资源命中缓存）、直接访问业务模块。
- 取件入口消费冷启动报告核算终端真实待传输量：一台已有共享脚本、一台只取过入口文档，当天剩余额度只够一台完成更新，两种排队顺序都成立；额度在服务端原子扣减，页面数字不能当作领取凭证。签收回传前掉线的终端，恢复后状态以实际收到的代码为准（收齐即可离线办案，未收齐可接着取件）。

接口：`/api/first-screen/rounds`（轮次、报告、逐项核对、导出、采集、结束录制），`/api/pickup/*`（额度状态、领取、签收、演示复位）。数据独立存放于 `backend/runtime/first_screen.sqlite3`。
