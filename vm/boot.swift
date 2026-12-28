import Foundation
import Virtualization

final class Observer: NSObject, VZVirtualMachineDelegate {
    func guestDidStop(_ virtualMachine: VZVirtualMachine) {
        FileHandle.standardError.write(Data("VZ stopped\n".utf8))
        exit(0)
    }
    func virtualMachine(_ virtualMachine: VZVirtualMachine, didStopWithError error: Error) {
        FileHandle.standardError.write(Data("VZ failed\n".utf8))
        exit(1)
    }
}

let config = VZVirtualMachineConfiguration()
let loader = VZEFIBootLoader()
let vars = URL(fileURLWithPath: "efi")
loader.variableStore = FileManager.default.fileExists(atPath: vars.path)
    ? VZEFIVariableStore(url: vars) : try VZEFIVariableStore(creatingVariableStoreAt: vars)
config.bootLoader = loader
config.cpuCount = Int(CommandLine.arguments[1])!
config.memorySize = UInt64(CommandLine.arguments[2])! << 30
let uplink = VZVirtioNetworkDeviceConfiguration()
uplink.macAddress = VZMACAddress(string: CommandLine.arguments[3])!
uplink.attachment = VZNATNetworkDeviceAttachment()
config.networkDevices = [uplink]
config.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]
let serial = VZVirtioConsoleDeviceSerialPortConfiguration()
serial.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: .standardInput,
                                                      fileHandleForWriting: .standardOutput)
config.serialPorts = [serial]
for path in CommandLine.arguments.dropFirst(4) {
    let url = URL(fileURLWithPath: path)
    let info = try url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey])
    precondition(info.isRegularFile == true && info.isSymbolicLink == false)
    let disk = try VZDiskImageStorageDeviceAttachment(url: url, readOnly: path != "disk.raw")
    config.storageDevices.append(VZVirtioBlockDeviceConfiguration(attachment: disk))
}
let management = FileManager.default.fileExists(atPath: "identity.pub")
if management { config.socketDevices = [VZVirtioSocketDeviceConfiguration()] }
try config.validate()
let observer = Observer()
let vm = VZVirtualMachine(configuration: config)
vm.delegate = observer
signal(SIGUSR1, SIG_IGN)
let stop = DispatchSource.makeSignalSource(signal: SIGUSR1, queue: .main)
stop.setEventHandler { try? vm.requestStop() }
stop.resume()
func forward(_ origin: Int32, _ target: Int32, _ ref: VZVirtioSocketConnection) {
    var bytes = [UInt8](repeating: 0, count: 65536)
    while true {
        let n = read(origin, &bytes, bytes.count)
        if n <= 0 { break }
        var done = 0
        while done < n {
            let count = bytes.withUnsafeBytes { write(target, $0.baseAddress! + done, n - done) }
            if count <= 0 { return }
            done += count
        }
    }
    shutdown(target, SHUT_WR)
    withExtendedLifetime(ref) {}
}

var listener: DispatchSourceRead?
func sshBridge() {
    signal(SIGPIPE, SIG_IGN)
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    var address = sockaddr_un()
    address.sun_family = sa_family_t(AF_UNIX)
    unlink("ssh.sock")
    withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: "ssh.sock".utf8CString.map { UInt8($0) }) }
    let status = withUnsafePointer(to: &address) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
        }
    }
    precondition(status == 0 && listen(fd, 2) == 0)
    listener = DispatchSource.makeReadSource(fileDescriptor: fd, queue: .main)
    listener!.setEventHandler {
        let peer = accept(fd, nil, nil)
        if peer < 0 { return }
        let device = vm.socketDevices[0] as! VZVirtioSocketDevice
        device.connect(toPort: 22) { result in
            guard case .success(let conn) = result else { close(peer); return }
            let group = DispatchGroup()
            DispatchQueue.global().async(group: group) { forward(peer, conn.fileDescriptor, conn) }
            DispatchQueue.global().async(group: group) { forward(conn.fileDescriptor, peer, conn) }
            group.notify(queue: .main) { close(peer); conn.close() }
        }
    }
    listener!.resume()
}
vm.start { result in
    if management { sshBridge() }
    if case .failure = result { exit(2) }
    FileHandle.standardError.write(Data("VZ started\n".utf8))
}
dispatchMain()
