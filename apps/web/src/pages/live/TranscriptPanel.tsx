import { Component } from "react";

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
      const target = mapped?.id ?? source;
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
    let left = 0;
    // 对照明细可能独占一屏。退出对照时回到这条依据的来源，不能跳到下一段。
    const articles =
      switching && previous.edition === "compare"
        ? node.querySelectorAll<HTMLElement>("article, [data-comparison-source]")
        : node.getElementsByTagName("article");
    let right = articles.length;
    while (left < right) {
      const mid = Math.floor((left + right) / 2);
      const child = articles.item(mid);
      if (!child) return null;
      if (child.getBoundingClientRect().bottom <= top) left = mid + 1;
      else right = mid;
    }
    const row = articles.item(left);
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
    const offset = measured.getBoundingClientRect().top - panel.getBoundingClientRect().top;
    if (offset !== position.offset) {
      panel.scrollTop += offset - position.offset;
      this.props.onAutoScroll(panel);
    }
    if (_prev.edition !== this.props.edition) this.props.onEditionPosition(panel.scrollTop);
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
        className="app-scrollbar min-h-36 flex-1 overflow-y-auto overscroll-contain px-3 pb-3 text-sm empty:hidden focus-visible:-outline-offset-2 @[48rem]:min-h-0"
      >
        {this.props.children}
      </div>
    );
  }
}
