// Screen-stack helpers extracted from StatusController: page lookup, screen
// refresh/dispose, navigation view mapping, and per-screen open preparation.
import type { Component } from "@earendil-works/pi-tui";
import type { ScreenView, StatusHost } from "./contracts.ts";

export type ScreenPage = Exclude<ScreenView, "chat">;

export function pageFor(host: StatusHost, screen: ScreenPage): Component {
	return screen === "status" ? host.statusPage() : host.changesPage();
}

export function refreshScreen(host: StatusHost, screen: ScreenView, refreshStatus: () => void): void {
	if (screen === "status") refreshStatus();
	else if (screen === "changes") host.refreshChanges();
}

export function disposePage(host: StatusHost, screen: ScreenView): void {
	if (screen === "status") host.statusPage().dispose();
	else if (screen === "changes") host.changesPage().dispose();
}

export function navView(screen: ScreenView): "chat" | "activity" | "changes" {
	return screen === "status" ? "activity" : screen;
}

/** Keep Activity › Harnesses polling whenever the status screen refreshes on it. */
export function refreshHarnessesIfVisible(host: StatusHost, screen: ScreenView): void {
	if (screen !== "status") return;
	const page = host.statusPage() as { filterId?: () => string };
	if (typeof page.filterId === "function" && page.filterId() === "harnesses") host.refreshHarnesses?.();
}

export function startScreen(
	host: StatusHost,
	screen: ScreenPage,
	hooks: { resetStatus: () => void; refreshStatus: () => void },
): void {
	if (screen === "status") {
		hooks.resetStatus();
		hooks.refreshStatus();
	} else {
		host.setChangesError("");
		host.syncChangesSelection();
		host.ensureChangesDiff();
		host.refreshChanges();
	}
}
