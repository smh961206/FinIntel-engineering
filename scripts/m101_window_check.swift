// 仅查看窗口层次、归属与几何，不请求截图或输出其他应用的信息。
import AppKit

typealias Entry = [String: Any]

func bounds(_ item: Entry) -> CGRect? {
    guard let data = item[kCGWindowBounds as String] as? Entry,
          let rect = CGRect(dictionaryRepresentation: data as CFDictionary),
          rect.minX.isFinite, rect.minY.isFinite, rect.maxX.isFinite, rect.maxY.isFinite,
          rect.size.width >= 0, rect.size.height >= 0 else { return nil }
    return rect
}

enum Result: Equatable {
    case invalid, ambiguous, covered, panelAbsent, replaced
    case target(UInt32, CGRect)
}

func inspect(_ windows: [Entry], pid: Int, expected: UInt32? = nil,
             panel: Int? = nil, locateOnly: Bool = false) -> Result {
    var target: Int?
    for (index, item) in windows.enumerated() {
        guard let owner = item[kCGWindowOwnerPID as String] as? Int,
              let layer = item[kCGWindowLayer as String] as? Int else { return .invalid }
        if owner == pid && layer == 0 {
            guard target == nil else { return .ambiguous }
            target = index
        }
    }
    guard let index = target, let rect = bounds(windows[index]),
          rect.width >= 320, rect.height >= 240,
          let number = windows[index][kCGWindowNumber as String] as? UInt32,
          number > 0 else { return .ambiguous }
    if let expected, number != expected { return .replaced }
    if locateOnly { return .target(number, rect) }
    for item in windows.prefix(index) {
        guard let other = bounds(item) else { return .invalid }
        let hit = rect.intersection(other)
        if !hit.isNull && hit.width > 0 && hit.height > 0 {
            if let panel, item[kCGWindowOwnerPID as String] as? Int != panel { continue }
            return .covered
        }
    }
    return panel == nil ? .target(number, rect) : .panelAbsent
}

#if WINDOW_TEST
let base = CGRect(x: -660, y: -22, width: 640, height: 480)
func entry(_ rect: CGRect, _ pid: Int) -> Entry {
    [kCGWindowOwnerPID as String: pid, kCGWindowLayer as String: 0,
     kCGWindowNumber as String: UInt32(pid), kCGWindowBounds as String: rect.dictionaryRepresentation]
}
let target = entry(base, 10)
let front = entry(base, 11)
let cases: [(String, [Entry], Result)] = [
    ("负坐标", [target], .target(10, base)),
    ("下层重合", [target, front], .target(10, base)),
    ("上层重合", [front, target], .covered),
    ("边缘相接", [entry(base.offsetBy(dx: 640, dy: 0), 11), target], .target(10, base)),
    ("一单位重叠", [entry(base.offsetBy(dx: 639, dy: 0), 11), target], .covered),
    ("不同显示区域", [entry(base.offsetBy(dx: 900, dy: 0), 11), target], .target(10, base)),
    ("缺少窗口", [], .ambiguous),
    ("同进程双窗口", [target, target], .ambiguous),
    ("缺少归属", [front.filter { $0.key != kCGWindowOwnerPID as String }, target], .invalid),
    ("缺少层级", [target.filter { $0.key != kCGWindowLayer as String }], .invalid),
    ("缺少几何", [front.filter { $0.key != kCGWindowBounds as String }, target], .invalid),
    ("缺少编号", [target.filter { $0.key != kCGWindowNumber as String }], .ambiguous),
]
for (name, list, expected) in cases {
    precondition(inspect(list, pid: 10) == expected, name)
}
precondition(inspect([target], pid: 10, expected: 9) == .replaced)
precondition(inspect([front, target], pid: 10, panel: 12) == .panelAbsent)
print("合成窗口检查通过", cases.count + 2)
#else
let args = CommandLine.arguments
guard args.count == 3, let pid = Int(args[1]), pid > 1,
      let windows = CGWindowListCopyWindowInfo(
        [.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID
      ) as? [Entry] else { exit(2) }
let panel = args[2].hasPrefix("panel=") ? Int(args[2].dropFirst(6)) : nil
let expected = args[2].hasPrefix("check=") ? UInt32(args[2].dropFirst(6)) : nil
guard ["check", "cover"].contains(args[2]) || panel != nil || expected != nil else { exit(2) }
switch inspect(windows, pid: pid, expected: expected, panel: panel, locateOnly: args[2] == "cover") {
case .invalid: exit(2)
case .ambiguous: exit(3)
case .covered: exit(4)
case .panelAbsent: exit(5)
case .replaced: exit(6)
case let .target(number, rect):
    if args[2] == "cover" {
        // 仅供合成测试。非激活面板不接受输入，短暂覆盖测试窗口中央。
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        guard let screen = NSScreen.screens.first else { exit(2) }
        let panel = NSPanel(
            contentRect: NSRect(x: rect.midX - 55, y: screen.frame.maxY - rect.midY - 24,
                                width: 110, height: 48),
            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.backgroundColor = .systemOrange
        panel.level = .floating
        panel.ignoresMouseEvents = true
        panel.hidesOnDeactivate = false
        panel.orderFrontRegardless()
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { exit(0) }
        app.run()
        exit(0)
    }
    print(number)
}
#endif
