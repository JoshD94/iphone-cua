import ActivityKit
import SwiftUI
import UIKit
import UserNotifications
import WidgetKit

@main
struct AgentGateApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject private var store = Store.shared

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(store)
                .onOpenURL { url in
                    if url.host == "request" { store.focus = url.lastPathComponent }
                    Task { await store.refresh() }
                }
        }
    }
}

final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    func application(_ application: UIApplication, didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        let allow30 = UNNotificationAction(identifier: "ALLOW30", title: "Allow 30 min", options: [.authenticationRequired])
        let allow60 = UNNotificationAction(identifier: "ALLOW60", title: "Allow 1 h", options: [.authenticationRequired])
        let later = UNNotificationAction(identifier: "LATER", title: "Later…", options: [.foreground])
        let deny = UNNotificationAction(identifier: "DENY", title: "Deny", options: [.destructive])
        let accept = UNNotificationAction(identifier: "ACCEPT", title: "✓ Schedule it", options: [.authenticationRequired])
        let decline = UNNotificationAction(identifier: "DENY", title: "✗ Decline", options: [.destructive])
        let now = UNNotificationAction(identifier: "NOW", title: "Now", options: [.authenticationRequired])
        let stop = UNNotificationAction(identifier: "STOP", title: "Stop", options: [.destructive])
        center.setNotificationCategories([
            UNNotificationCategory(identifier: "AGENT_REQUEST", actions: [allow30, allow60, later, deny], intentIdentifiers: []),
            UNNotificationCategory(identifier: "AGENT_PROPOSAL", actions: [accept, decline, now], intentIdentifiers: []),
            UNNotificationCategory(identifier: "AGENT_ACTIVE", actions: [stop], intentIdentifiers: []),
        ])
        center.requestAuthorization(options: [.alert, .sound, .badge, .timeSensitive]) { granted, _ in
            if granted { DispatchQueue.main.async { application.registerForRemoteNotifications() } }
        }
        Task { await ActivitySync.watchTokens() }
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        let hex = deviceToken.map { String(format: "%02x", $0) }.joined()
        Task { try? await Gate.shared.register(["device_token": hex, "env": "development"]) }
    }

    func application(_ application: UIApplication, didReceiveRemoteNotification userInfo: [AnyHashable: Any]) async -> UIBackgroundFetchResult {
        await Store.shared.refresh()
        return .newData
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        Task { await Store.shared.refresh() }
        return [.banner, .sound, .list]
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let info = response.notification.request.content.userInfo
        let rid = info["rid"] as? String ?? ""
        let tok = info["tok"] as? String
        let exp = info["exp"] as? Double
        let minutes = info["minutes"] as? Int ?? 30
        switch response.actionIdentifier {
        case "ALLOW30":
            try? await Gate.shared.decide(rid, "allow", minutes: 30, tok: tok, exp: exp)
        case "ALLOW60":
            try? await Gate.shared.decide(rid, "allow", minutes: 60, tok: tok, exp: exp)
        case "ACCEPT":
            try? await Gate.shared.decide(rid, "accept", tok: tok, exp: exp)
        case "NOW":
            try? await Gate.shared.decide(rid, "now", minutes: min(max(minutes, 1), 120), tok: tok, exp: exp)
        case "DENY":
            try? await Gate.shared.decide(rid, "deny", tok: tok, exp: exp)
        case "STOP":
            try? await Gate.shared.stop()
        default:
            await MainActor.run {
                Store.shared.focus = rid
                Store.shared.scheduling = response.actionIdentifier == "LATER" ? rid : nil
            }
        }
        await Store.shared.refresh()
    }
}

enum ActivitySync {
    static func watchTokens() async {
        Task {
            for await data in Activity<AgentActivityAttributes>.pushToStartTokenUpdates {
                let hex = data.map { String(format: "%02x", $0) }.joined()
                try? await Gate.shared.register(["start_token": hex])
            }
        }
        Task {
            for await activity in Activity<AgentActivityAttributes>.activityUpdates {
                Task {
                    for await data in activity.pushTokenUpdates {
                        let hex = data.map { String(format: "%02x", $0) }.joined()
                        try? await Gate.shared.register(["activity_token": hex])
                    }
                }
            }
        }
    }

    @MainActor
    static func sync(_ session: GateSession?) async {
        let current = Activity<AgentActivityAttributes>.activities
        guard let session, session.until > Date().timeIntervalSince1970 else {
            for a in current { await a.end(nil, dismissalPolicy: .immediate) }
            return
        }
        let state = AgentActivityAttributes.ContentState(agent: session.agent, reason: session.reason, until: Date(timeIntervalSince1970: session.until))
        let content = ActivityContent(state: state, staleDate: state.until)
        if let a = current.first {
            if a.content.state != state { await a.update(content) }
            for extra in current.dropFirst() { await extra.end(nil, dismissalPolicy: .immediate) }
        } else if ActivityAuthorizationInfo().areActivitiesEnabled {
            _ = try? Activity.request(attributes: AgentActivityAttributes(title: "Agent"), content: content, pushType: .token)
        }
    }
}

@MainActor
final class Store: ObservableObject {
    static let shared = Store()

    @Published var state: GateState?
    @Published var error: String?
    @Published var focus: String?
    @Published var scheduling: String?
    @Published var busy = false

    func refresh() async {
        do {
            let s = try await Gate.shared.state()
            state = s
            error = nil
            await ActivitySync.sync(s.session)
            ControlCenter.shared.reloadAllControls()
        } catch {
            self.error = error.localizedDescription
        }
    }

    func run(_ work: @escaping () async throws -> Void) {
        busy = true
        Task {
            do { try await work() } catch { self.error = error.localizedDescription }
            await refresh()
            busy = false
        }
    }
}
