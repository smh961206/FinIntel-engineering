// 单次只读实验。来宾串口只能向本机报告预定义状态。
import AppKit
import Virtualization

@main @MainActor
final class Console: NSObject, NSWindowDelegate, @MainActor VZVirtualMachineDelegate {
    let pipe = Pipe()
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 800, height: 600),
                          styleMask: [.titled, .closable], backing: .buffered, defer: false)
    var vm: VZVirtualMachine!
    var buffer = ""
    var stopping = false
    var verifiedPeer = false
    var attached = false
    let mode = CommandLine.arguments[3]

    static func main() throws {
        let app = NSApplication.shared
        app.setActivationPolicy(.regular)
        let console = Console()
        try console.start()
        withExtendedLifetime(console) { app.run() }
    }

    func start() throws {
        let args = CommandLine.arguments
        let config = VZVirtualMachineConfiguration()
        config.cpuCount = 2
        config.memorySize = 512 * 1024 * 1024
        let loader = VZLinuxBootLoader(kernelURL: URL(fileURLWithPath: args[1]))
        loader.commandLine = "console=hvc0 root=/dev/vda ro rootwait init=/init quiet panic=-1"
        config.bootLoader = loader
        let disk = try VZDiskImageStorageDeviceAttachment(
            url: URL(fileURLWithPath: args[2]), readOnly: true)
        config.storageDevices = [VZVirtioBlockDeviceConfiguration(attachment: disk)]
        let display = VZVirtioGraphicsDeviceConfiguration()
        display.scanouts = [VZVirtioGraphicsScanoutConfiguration(widthInPixels: 800, heightInPixels: 600)]
        config.graphicsDevices = [display]
        config.pointingDevices = [VZUSBScreenCoordinatePointingDeviceConfiguration()]
        let serial = VZVirtioConsoleDeviceSerialPortConfiguration()
        serial.attachment = VZFileHandleSerialPortAttachment(
            fileHandleForReading: nil, fileHandleForWriting: pipe.fileHandleForWriting)
        config.serialPorts = [serial]
        precondition(config.networkDevices.isEmpty && config.directorySharingDevices.isEmpty
            && config.keyboards.isEmpty && config.socketDevices.isEmpty && config.consoleDevices.isEmpty)
        try config.validate()
        print("配置检查通过，单只读盘、单显示、无网卡、共享、键盘和通用通信设备")
        vm = VZVirtualMachine(configuration: config)
        vm.delegate = self
        window.title = "FinIntel · 离线图形测试"
        window.delegate = self
        window.isReleasedWhenClosed = false
        window.center()
        pipe.fileHandleForReading.readabilityHandler = { [weak self] file in
            let bytes = file.availableData
            DispatchQueue.main.async { self?.receive(bytes) }
        }
        vm.start { result in
            if case .failure = result { print("启动失败"); exit(1) }
            print("虚拟机启动")
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 25) { self.finish(1, "超时") }
    }

    func receive(_ data: Data) {
        guard !stopping, !data.isEmpty else { return }
        buffer += String(decoding: data, as: UTF8.self)
        while let end = buffer.firstIndex(where: { $0.isNewline }) {
            let line = buffer[..<end].trimmingCharacters(in: .whitespacesAndNewlines)
            buffer.removeSubrange(...end)
            if line.hasPrefix("DEMO-FAIL") { print(line.prefix(30)); finish(1, "来宾检查未通过"); return }
            if line == "DEMO-PEER-DENIED" {
                verifiedPeer = true
                print("来宾普通进程无法打开显示控制、指针读写与串口写入设备")
            }
            if line == "DEMO-SECOND-SCANOUT-BUFFER" {
                guard mode == "switch", attached, window.isKeyWindow else {
                    finish(1, "切换实验条件不完整"); return
                }
                finish(2, "来宾已切换显示缓冲区，宿主视图仍绑定同一虚拟机，未证明窗口隔离")
                return
            }
            if line == "DEMO-READY" {
                guard verifiedPeer, !attached else { finish(1, "无效的显示请求"); return }
                attached = true
                let view = VZVirtualMachineView()
                view.virtualMachine = vm
                view.capturesSystemKeys = false
                window.contentView = view
                window.makeKeyAndOrderFront(nil)
                NSApp.activate(ignoringOtherApps: true)
                print("单显示合成缓冲区已就绪")
                if mode == "switch" { continue }
                DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
                    guard self.window.isKeyWindow else { self.finish(1, "未取得前台"); return }
                    if self.mode == "focus" { self.window.orderOut(nil) }
                    else { self.finish(0, "合成显示实验结束") }
                }
            }
        }
        if buffer.count > 8192 { finish(1, "串口异常") }
    }

    func finish(_ code: Int32, _ status: String) {
        guard !stopping else { return }
        stopping = true
        window.orderOut(nil)
        window.contentView = nil
        print(status)
        vm.stop { error in exit(error == nil ? code : 1) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 4) { exit(1) }
    }

    func windowWillClose(_ notification: Notification) { finish(1, "已关闭") }
    func windowDidResignKey(_ notification: Notification) { finish(mode == "focus" ? 0 : 1, "失焦终止") }
    func guestDidStop(_ virtualMachine: VZVirtualMachine) { if !stopping { exit(1) } }
    func virtualMachine(_ virtualMachine: VZVirtualMachine, didStopWithError error: Error) { exit(1) }
}
