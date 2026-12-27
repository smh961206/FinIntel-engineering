/** 有些输入法先发 compositionend 再发确认键，第二个事件只标记 229。 */
export function isComposingKey(event: KeyboardEvent): boolean {
  // eslint-disable-next-line @typescript-eslint/no-deprecated
  return event.isComposing || event.keyCode === 229;
}
