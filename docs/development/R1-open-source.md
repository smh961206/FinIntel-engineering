# M0-08 内容页签与分段选择的 GitHub 调研

对应 D16-04、D16-07、D17-14～15。通过 GitHub 只读接口按提交时间倒序核对公开仓库。下列日期为此次可查的仓库最近提交时间（UTC），版本来自同一提交的包清单，不代表最新 npm 发布或控件最后修改时间。

| 上游与维护证据 | 解决的问题、结构与依赖 | 在本项目中的取舍 |
|---|---|---|
| Radix Primitives [2026-12-26 · fb7f2bc1](https://github.com/radix-ui/primitives/commit/fb7f2bc1c312640e07843c5ed49ab9c4b0dea6e7)，[MIT](https://github.com/radix-ui/primitives/blob/fb7f2bc1c312640e07843c5ed49ab9c4b0dea6e7/LICENSE)。[React Tabs](https://github.com/radix-ui/primitives/blob/fb7f2bc1c312640e07843c5ed49ab9c4b0dea6e7/packages/react/tabs/package.json)、[Toggle Group](https://github.com/radix-ui/primitives/blob/fb7f2bc1c312640e07843c5ed49ab9c4b0dea6e7/packages/react/toggle-group/package.json) 均为 1.2.7 | [内容页签](https://github.com/radix-ui/primitives/blob/fb7f2bc1c312640e07843c5ed49ab9c4b0dea6e7/packages/react/tabs/src/tabs.tsx#L178-L217)关联选中项与面板，可自动或手动激活。两组控件复用 [Roving Focus](https://github.com/radix-ui/primitives/blob/fb7f2bc1c312640e07843c5ed49ab9c4b0dea6e7/packages/react/roving-focus/src/roving-focus-group.tsx#L392-L458)、方向、上下文和受控状态模块，宿主提供 React 与 React DOM。 | 借鉴组内方向键移动、首尾定位、跳过禁用和保留组合键。[单选组允许取消到空值](https://github.com/radix-ui/primitives/blob/fb7f2bc1c312640e07843c5ed49ab9c4b0dea6e7/packages/react/toggle-group/src/toggle-group.tsx#L87-L115)，任务视图等必选条件不应照搬。 |
| Adobe React Spectrum [2026-12-22 · 5b5b089c](https://github.com/adobe/react-spectrum/commit/5b5b089cd856dbf76a2b893fb75a588fb381838c)，[Apache-2.0](https://github.com/adobe/react-spectrum/blob/5b5b089cd856dbf76a2b893fb75a588fb381838c/LICENSE)。[React Aria Components 1.23.0](https://github.com/adobe/react-spectrum/blob/5b5b089cd856dbf76a2b893fb75a588fb381838c/packages/react-aria-components/package.json) | [Tabs](https://github.com/adobe/react-spectrum/blob/5b5b089cd856dbf76a2b893fb75a588fb381838c/packages/react-aria-components/src/Tabs.tsx#L285-L362) 与 [ToggleButtonGroup](https://github.com/adobe/react-spectrum/blob/5b5b089cd856dbf76a2b893fb75a588fb381838c/packages/react-aria-components/src/ToggleButtonGroup.tsx#L69-L101) 分开建模。React Stately 3.52.0 管选择状态，React Aria 3.54.0 处理交互，组件暴露[选中、按下、焦点及禁用状态](https://github.com/adobe/react-spectrum/blob/5b5b089cd856dbf76a2b893fb75a588fb381838c/packages/react-aria-components/src/Tabs.tsx#L421-L476)。 | 让选中线、键盘焦点与按压反馈可分别辨认。现阶段复用本地受控组件，避免重复引入集合、选择及焦点管理逻辑。 |

## 本轮决定与复验

- 保留应用标签、内容切换和筛选三种职责。有对应面板的 `Tabs` 保留 `tablist / tab / tabpanel` 及双向标识。当前 `ContentTabs` 调用方未统一提供面板关系，先用具名按钮组和 `aria-pressed`，用下划线标出当前内容。筛选 `SegmentedControl` 保留分段块，不生成虚假的面板关联。
- 一组一个 Tab 停靠点。方向键、Home、End 只处理本组可用选项，业务已处理的按键不重复触发。切换若引入昂贵操作或网络延迟，应改为移动焦点后按 Enter 或空格确认。150/180ms 和触控 44px 来自本项目设计规则。
- 复验键盘来回切组、无匹配筛选、禁用项、直播已有快捷键和面板关联。浏览器另验浅深主题、窄屏、焦点不裁切及减少动效。仅研究行为与架构，未复制源码、引入依赖或改变许可证清单。
