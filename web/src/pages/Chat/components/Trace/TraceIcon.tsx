import type { ChatStep } from "@/api/types";
import { ChatIcon } from "@/icons/ChatIcon";
import { GlobeIcon } from "@/icons/GlobeIcon";
import { HistoryIcon } from "@/icons/HistoryIcon";
import { LayersIcon } from "@/icons/LayersIcon";
import { PanelIcon } from "@/icons/PanelIcon";
import { SearchIcon } from "@/icons/SearchIcon";
import { SparkIcon } from "@/icons/SparkIcon";
import { ToolIcon } from "@/icons/ToolIcon";

/** 工具名 → 图标：一眼分清是在查知识库、联网、翻旧会话，还是压缩上下文 */
export const TOOL_ICONS = {
  search_knowledge: SearchIcon,
  read_document: PanelIcon,
  web_search: GlobeIcon,
  read_url: GlobeIcon,
  search_history: ChatIcon,
  // 按范围细分：本会话历史用时钟，其他会话用气泡；旧的 search_history 仍走气泡
  search_history_session: HistoryIcon,
  search_history_all: ChatIcon,
  compact_history: LayersIcon,
} as const;

type ToolIconKey = keyof typeof TOOL_ICONS;

/** 步骤用哪一类图标；旧轨迹没有 name、未来新增的工具都退回通用扳手 */
export function toolIconName(step: ChatStep): ToolIconKey | "tool" | "thinking" {
  if (step.kind !== "tool") return "thinking";
  const name = step.name;
  return name && name in TOOL_ICONS ? (name as ToolIconKey) : "tool";
}

interface Props {
  step: ChatStep;
  className?: string;
}

export function TraceIcon({ step, className }: Props) {
  const key = toolIconName(step);
  if (key === "thinking") return <SparkIcon className={className} />;
  const Icon = key === "tool" ? ToolIcon : TOOL_ICONS[key];
  return <Icon className={className} size={14} />;
}
