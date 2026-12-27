import { Component } from "react";
import { firstReadingRow } from "./useTranscriptResume";

import type { ApiSchemas } from "../../api/client";
import { editionSentence, type Edition } from "./readingEdition";
import type { ReadingSentence } from "./transcriptGroups";

interface TranscriptProps {
  edition: Edition;
  sentences: readonly ReadingSentence[];
  sources: ReadonlyMap<string, ApiSchemas["TranscriptSegment"]>;
  onEditionPosition: (top: number) => void;

  panel: React.RefObject<HTMLDivElement | null>;
  onScroll: React.UIEventHandler<HTMLDivElement>;
  onAutoScroll: (panel: HTMLDivElement) => void;
  onManualScroll: () => void;
  reviewFilter: string | null;
  keepVisibleId: string | undefined;
  onMissing: (id: string) => void;
  children: React.ReactNode;
}

type ReadingPosition = { row: Element; offset: number; useText: boolean; target?: string } | null;

// 只有 DOM 更新前才能测得旧稿的位置。复用同一分片节点，不按估算行高或时间定位。
export class TranscriptPanel extends Component<TranscriptProps> {
  override getSnapshotBeforeUpdate(previous: TranscriptProps): ReadingPosition {
    const { reviewFilter, panel } = this.props;
    const node = panel.current;
    const switching = previous.edition !== this.props.edition;
    if (
      !node?.clientHeight ||
      (!switching && (reviewFilter === null || reviewFilter !== previous.reviewFilter))
    )
      return null;
    const snapshot = (row: HTMLElement, offset: number, useText: boolean) => {
      const position = { row, offset, useText };
      if (!switching) return position;
      // DOM 节点及其 id 可能被复用，必须在更新前取出旧句的真正来源。
      const line = previous.sentences.find((item) => item.id === row.dataset.segmentId);
      const mapped =
        line &&
        editionSentence(
          { line, raw: previous.edition === "raw" },
          this.props.edition === "raw",
          this.props.sentences,
          this.props.sources,
          true,
        );
      const source = row.dataset.sourceSegmentIds?.split(" ")[0];
      // 优先保留已核对的显式分片或搜索命中，不能把合句首片当成用户选中的来源。
      const preferred = useText && this.props.keepVisibleId;
      const sameSource =
        preferred &&
        line &&
        this.props.sentences.some(
          (item) =>
            item.id === preferred && item.sourceIds.some((id) => line.sourceIds.includes(id)),
        );
      const target = sameSource ? preferred : (mapped?.id ?? source);
      return target ? { ...position, target } : position;
    };
    const bounds = node.getBoundingClientRect();
    const top = bounds.top;
    const preferredId = previous.keepVisibleId;
    if (preferredId) {
      const preferred = Array.from(node.getElementsByTagName("article")).find(
        (row) => row.dataset.segmentId === preferredId,
      );
      const rect = preferred?.querySelector("[data-source]")?.getBoundingClientRect();
      if (preferred && rect && rect.top < bounds.bottom && rect.bottom > top) {
        return snapshot(preferred, rect.top - top, true);
      }
    }
    const row = firstReadingRow(node, top, switching && previous.edition === "compare");
    if (!row) return null;
    const offset = row.getBoundingClientRect().top - top;
    if (row.dataset.comparisonSource) {
      return {
        row,
        offset: Math.max(0, offset),
        useText: false,
        target: row.dataset.comparisonSource,
      };
    }
    return snapshot(row, offset, false);
  }

  override componentDidUpdate(_prev: TranscriptProps, _state: unknown, position: ReadingPosition) {
    const panel = this.props.panel.current;
    if (!panel?.clientHeight) return;
    if (!position) {
      if (_prev.edition !== this.props.edition) this.props.onEditionPosition(panel.scrollTop);
      return;
    }
    const id = position.target ?? position.row.getAttribute("data-segment-id");
    let row: Element | undefined =
      !position.target && panel.contains(position.row) ? position.row : undefined;
    if (!row) {
      const rows = Array.from(panel.getElementsByTagName("article"));
      row = rows.find((node) => node.dataset.segmentId === id);
      if (!row && position.target)
        row = rows.find((node) =>
          node.dataset.sourceSegmentIds?.split(" ").includes(position.target ?? ""),
        );
      if (!row && !position.target) {
        const source = position.row.getAttribute("data-source-segment-ids")?.split(" ")[0];
        const sourceOffset = Number(position.row.getAttribute("data-source-char-start") ?? 0);
        const sourceRows = rows.filter(
          (node) => source && node.dataset.sourceSegmentIds?.split(" ").includes(source),
        );
        row =
          sourceRows
            .filter(
              (node) =>
                node.dataset.sourceSegmentIds?.split(" ")[0] === source &&
                Number(node.dataset.sourceCharStart ?? 0) <= sourceOffset,
            )
            .at(-1) ?? sourceRows[0];
      }
    }
    if (!row) {
      // 搜索期间优先保持命中定位，普通阅读中原分片消失才提示。
      if (id && !this.props.reviewFilter) this.props.onMissing(id);
      return;
    }
    const measured = position.useText ? (row.querySelector("[data-source]") ?? row) : row;
    const rect = measured.getBoundingClientRect();
    const offset = rect.top - panel.getBoundingClientRect().top;
    const switching = _prev.edition !== this.props.edition;
    // 长句换成短句后，原来的负偏移可能让整句消失。
    const desired =
      switching && (position.offset + rect.height <= 0 || position.offset >= panel.clientHeight)
        ? 0
        : position.offset;
    if (offset !== desired) {
      panel.scrollTop += offset - desired;
      this.props.onAutoScroll(panel);
    }
    if (switching) {
      // 窄屏点按版本按钮可能只露出工具栏。仅在对应句落到工作区下方时滚动外层，
      // 不移动仍在视口内的段落，不改变播放器的位置或焦点。
      const bottom =
        panel.closest("#app-workspace")?.getBoundingClientRect().bottom ?? window.innerHeight;
      const visibleTop = Math.max(
        panel.getBoundingClientRect().top,
        measured.getBoundingClientRect().top,
      );
      if (visibleTop >= Math.min(bottom, window.innerHeight) - 1) {
        panel.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
      this.props.onEditionPosition(panel.scrollTop);
    }
  }

  override render() {
    return (
      <div
        ref={this.props.panel}
        onScroll={this.props.onScroll}
        onWheel={this.props.onManualScroll}
        onTouchMove={this.props.onManualScroll}
        onKeyDown={(event) => {
          if (
            event.target === event.currentTarget &&
            ["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(event.key)
          )
            this.props.onManualScroll();
        }}
        tabIndex={0}
        aria-label="逐字稿分片"
        data-reading-compare={this.props.edition === "compare" || undefined}
        className="app-scrollbar min-h-36 flex-1 overflow-y-auto overscroll-contain px-3 pb-3 text-sm empty:hidden focus-visible:-outline-offset-2 @[48rem]:min-h-0"
      >
        {this.props.children}
      </div>
    );
  }
}
