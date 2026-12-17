import AppKit
import WebKit
import Foundation

let root = Bundle.main.bundleURL.deletingLastPathComponent()
let engine = root.appendingPathComponent("Engine")
let app = NSApplication.shared

final class Controller: NSObject, NSApplicationDelegate, WKScriptMessageHandler, WKNavigationDelegate {
    var window: NSWindow!
    var view: WKWebView!
    var worker = Process()
    let fromWorker = Pipe(), toWorker = Pipe()
    var currentFolder: URL?
    let sender = DispatchQueue(label:"Lantern.send")
    let pressure = DispatchSource.makeMemoryPressureSource(eventMask:[.warning, .critical],queue:.main)
    var quitting = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        signal(SIGPIPE, SIG_IGN)
        let menu = NSMenu()
        let mainMenu = NSMenuItem()
        menu.addItem(mainMenu)
        let a = NSMenu()
        a.addItem(withTitle:"About Lantern", action:#selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent:"")
        a.addItem(NSMenuItem.separator())
        a.addItem(withTitle:"Hide Lantern",action:#selector(NSApplication.hide(_:)),keyEquivalent:"h")
        a.addItem(withTitle:"Quit Lantern",action:#selector(NSApplication.terminate(_:)),keyEquivalent:"q")
        mainMenu.submenu=a
        let edit = NSMenu(title:"Edit")
        for (name,key,fn) in [("Undo","z","undo:"),("Redo","Z","redo:"),("Cut","x","cut:"),("Copy","c","copy:"),("Paste","v","paste:"),("Select All","a","selectAll:")] {
            edit.addItem(withTitle:name, action:Selector(fn),keyEquivalent:key)
        }
        let e=NSMenuItem()
        e.submenu=edit
        menu.addItem(e)
        let win=NSMenu(title:"Window")
        win.addItem(withTitle:"Minimize",action:#selector(NSWindow.performMiniaturize(_:)),keyEquivalent:"m")
        win.addItem(withTitle:"Close",action:#selector(NSWindow.performClose(_:)),keyEquivalent:"w")
        let w=NSMenuItem()
        w.submenu=win
        menu.addItem(w)
        app.mainMenu=menu
        let config=WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.userContentController.add(self, name:"lantern")
        view=WKWebView(frame:.zero, configuration:config)
        view.navigationDelegate=self
        window=NSWindow(contentRect:NSRect(x:0,y:0,width:1130,height:760),styleMask:[.titled,.closable,.miniaturizable,.resizable],backing:.buffered,defer:false)
        window.title="Lantern"
        window.contentMinSize=NSSize(width:830,height:590)
        window.contentView=view
        window.isReleasedWhenClosed=false
        window.center()
        window.setFrameAutosaveName("LanternWorkspace")
        window.makeKeyAndOrderFront(nil)
        app.activate(ignoringOtherApps:true)
        do {
            let html=try String(contentsOf:Bundle.main.resourceURL!.appendingPathComponent("ui.html"),encoding:.utf8)
            worker.executableURL=engine.appendingPathComponent("python/bin/python3.12")
            worker.currentDirectoryURL=engine
            worker.arguments=["-I","-B","-u",engine.appendingPathComponent("lantern.py").path]
            var env=["PATH":"/usr/bin:/bin:/usr/sbin:/sbin","LANG":"en_US.UTF-8"]
            for key in ["HOME","TMPDIR","USER"] {env[key]=ProcessInfo.processInfo.environment[key]}
            worker.environment=env
            worker.standardInput=toWorker
            worker.standardOutput=fromWorker
            worker.standardError=FileHandle.standardError
            worker.terminationHandler = { [weak self] task in
                DispatchQueue.main.async {
                    guard let self=self,!self.quitting else{return}
                    self.problem("The local engine stopped. Quit and reopen Lantern. Keep the app beside its Engine folder.")
                }
            }
            try worker.run()
            DispatchQueue.global(qos:.userInitiated).async { [weak self] in
                guard let self=self else{return}
                var pending=Data()
                let file=self.fromWorker.fileHandleForReading
                while true {
                    let chunk=file.availableData
                    if chunk.isEmpty {break}
                    pending.append(chunk)
                    while let end=pending.firstIndex(of:10) {
                        let record=pending[..<end]
                        pending.removeSubrange(...end)
                        guard let obj=try? JSONSerialization.jsonObject(with:record) as? [String:Any] else {continue}
                        DispatchQueue.main.async {self.display(obj)}
                    }
                }
            }
            pressure.setEventHandler { [weak self] in
                guard let self=self else{return}
                self.send(["type":"pressure","critical":self.pressure.data.contains(.critical)])
            }
            pressure.resume()
            view.loadHTMLString(html,baseURL:nil)
        } catch {problem("Keep Lantern.app with its Engine folder. "+error.localizedDescription)}
    }
    func problem(_ reason:String) {
        let alert=NSAlert()
        alert.messageText="Lantern could not start"
        alert.informativeText=reason
        alert.runModal()
        app.terminate(nil)
    }
    func send(_ obj:[String:Any]) {
        guard var data=try? JSONSerialization.data(withJSONObject:obj) else{return}
        data.append(10)
        let packet=data
        sender.async { [weak self] in try? self?.toWorker.fileHandleForWriting.write(contentsOf:packet) }
    }
    func display(_ object:[String:Any]) {
        if let path=object["project"] as? String {currentFolder=URL(fileURLWithPath:path,isDirectory:true)}
        view.callAsyncJavaScript("window.receive(payload)", arguments:["payload":object],in:nil,in:.page,completionHandler:nil)
    }
    func userContentController(_ userContentController:WKUserContentController,didReceive message:WKScriptMessage) {
        guard message.frameInfo.isMainFrame,let obj=message.body as? [String:Any],let kind=obj["type"] as? String else{return}
        switch kind {
        case "copy":
            if let text=obj["text"] as? String {NSPasteboard.general.clearContents();NSPasteboard.general.setString(text,forType:.string)}
        case "choose":
            let panel=NSOpenPanel()
            panel.canChooseFiles=false
            panel.canChooseDirectories=true
            panel.canCreateDirectories=true
            panel.directoryURL=currentFolder
            panel.prompt="Use project"
            panel.message="Lantern may read text and PDF files in this project. Choose a dedicated folder."
            panel.beginSheetModal(for:window) { response in
                if response == .OK, let url=panel.url {self.send(["type":"choose","path":url.path])}
            }
        case "reveal": if let url=currentFolder {NSWorkspace.shared.open(url)}
        case "personal","ready","send","stop","settings","approve","new","select","delete","unload":send(obj)
        default: break
        }
    }
    func webView(_ webView:WKWebView,decidePolicyFor action:WKNavigationAction,decisionHandler:@escaping (WKNavigationActionPolicy)->Void) {
        decisionHandler(action.request.url?.absoluteString=="about:blank" && action.navigationType == .other ? .allow : .cancel)
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender:NSApplication)->Bool {true}
    func applicationWillTerminate(_ note:Notification) {
        quitting=true
        try? toWorker.fileHandleForWriting.close()
        if worker.isRunning {worker.terminate()}
    }
}
let delegate=Controller()
app.setActivationPolicy(.regular)
app.delegate=delegate
app.run()
