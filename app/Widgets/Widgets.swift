import ActivityKit
import AppIntents
import SwiftUI
import WidgetKit

@main
struct AgentGateWidgets: WidgetBundle {
    var body: some Widget {
        AgentLiveActivity()
        AgentAccessControl()
    }
}

struct AgentLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: AgentActivityAttributes.self) { ctx in
            HStack(spacing: 12) {
                Image(systemName: "iphone.radiowaves.left.and.right")
                    .font(.title2)
                    .foregroundStyle(.orange)
                VStack(alignment: .leading, spacing: 2) {
                    Text("\(ctx.state.agent) is using your iPhone").font(.headline)
                    Text(ctx.state.reason).font(.caption).lineLimit(1).foregroundStyle(.secondary)
                    Text(timerInterval: Date()...max(Date(), ctx.state.until), countsDown: true)
                        .font(.caption.monospacedDigit())
                }
                Spacer()
                Button(intent: StopAgentIntent()) {
                    Text("Stop").bold().padding(.horizontal, 6)
                }
                .tint(.red)
            }
            .padding()
            .activityBackgroundTint(Color.black.opacity(0.85))
        } dynamicIsland: { ctx in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Label("Agent", systemImage: "iphone.radiowaves.left.and.right").foregroundStyle(.orange)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    Text(timerInterval: Date()...max(Date(), ctx.state.until), countsDown: true)
                        .monospacedDigit()
                        .frame(maxWidth: 70)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    HStack {
                        Text("\(ctx.state.agent): \(ctx.state.reason)").font(.caption).lineLimit(2)
                        Spacer()
                        Button(intent: StopAgentIntent()) { Text("Stop").bold() }.tint(.red)
                    }
                }
            } compactLeading: {
                Image(systemName: "iphone.radiowaves.left.and.right").foregroundStyle(.orange)
            } compactTrailing: {
                Text(timerInterval: Date()...max(Date(), ctx.state.until), countsDown: true)
                    .monospacedDigit()
                    .frame(maxWidth: 44)
            } minimal: {
                Image(systemName: "iphone.radiowaves.left.and.right").foregroundStyle(.orange)
            }
        }
    }
}

struct AccessValueProvider: ControlValueProvider {
    var previewValue: Bool { false }

    func currentValue() async throws -> Bool {
        guard let s = try? await Gate.shared.state() else { return false }
        return s.session != nil
    }
}

struct AgentAccessControl: ControlWidget {
    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: "agentgate.access", provider: AccessValueProvider()) { on in
            ControlWidgetToggle("Agent access", isOn: on, action: SetAgentAccessIntent()) { isOn in
                Label(isOn ? "Agent on" : "Agent off", systemImage: isOn ? "iphone.radiowaves.left.and.right" : "iphone.slash")
            }
            .tint(.orange)
        }
        .displayName("Agent access")
        .description("Turn agent access to this iPhone on or off.")
    }
}
