# app/frontend/

React 18 + Vite + ReactFlow + Tailwind + shadcn/ui。状态管理不是标准 Redux：`use-node-state.ts` 用单例 `FlowStateManager` + 复合键 `flowId:nodeId` 做流隔离，`use-flow-connection.ts` 用单例 SSE 连接管理。

加载已保存 flow 时不得清空节点配置状态或重置已有运行时数据；隔离由 `useNodeState` 负责（已有回归测试见 `app/frontend/src/contexts/flow-context.test.tsx`）。
