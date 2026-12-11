import ActivityKit
import AppIntents
import WidgetKit

struct StopAgentIntent: LiveActivityIntent {
    static var title: LocalizedStringResource = "Stop agent"
    static var description = IntentDescription("Revoke the agent's access to this iPhone now.")

    func perform() async throws -> some IntentResult {
        try await Gate.shared.stop()
        for activity in Activity<AgentActivityAttributes>.activities {
            await activity.end(nil, dismissalPolicy: .immediate)
        }
        ControlCenter.shared.reloadAllControls()
        return .result()
    }
}

struct SetAgentAccessIntent: SetValueIntent {
    static var title: LocalizedStringResource = "Agent access"

    @Parameter(title: "Allowed")
    var value: Bool

    func perform() async throws -> some IntentResult {
        if value {
            try await Gate.shared.allowNow()
        } else {
            try await Gate.shared.stop()
            for activity in Activity<AgentActivityAttributes>.activities {
                await activity.end(nil, dismissalPolicy: .immediate)
            }
        }
        return .result()
    }
}
