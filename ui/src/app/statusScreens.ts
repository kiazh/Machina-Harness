// Screen-stack helpers extracted from StatusController: page lookup, screen
// refresh/dispose, navigation view mapping, and per-screen open preparation.
import type { Component } from "@earendil-works/pi-tui";
import type { ScreenView, StatusHost } from "./contracts.ts";

export type ScreenPage = Exclude<ScreenView, "chat">;

export function pageFor(host: StatusHost, screen: ScreenPage): Component {
	if (screen === "status") return host.statusPage();
	if (screen === "changes") return host.changesPage();
	return host.harnessesPage();
}

export function refreshScreen(host: StatusHost, screen: ScreenView, refreshStatus: () => void): void {
	if (screen === "status") refreshStatus();
	else if (screen === "changes") host.refreshChanges();
	else if (screen === "harnesses") host.refreshHarnesses();
}

export function disposePage(host: StatusHost, screen: ScreenView): void {
	if (screen === "status") host.statusPage().dispose();
	else if (screen === "changes") host.changesPage().dispose();
	else if (screen === "harnesses" && typeof host.harnessesPage === "function") host.harnessesPage().dispose();
}

export function navView(screen: ScreenView): "chat" | "activity" | "changes" {
	return screen === "status" ? "activity" : screen === "changes" ? "changes" : "chat";
}

export function startScreen(
	host: StatusHost,
	screen: ScreenPage,
	hooks: { resetStatus: () => void; refreshStatus: () => void },
): void {
	if (screen === "status") {
		hooks.resetStatus();
		hooks.refreshStatus();
	} else if (screen === "changes") {
		host.setChangesError("");
		host.syncChangesSelection();
		host.ensureChangesDiff();
		host.refreshChanges();
	} else {
		host.refreshHarnesses();
	}
}
