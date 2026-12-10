// Open one local path in the OS default application. Used only as the explicit
// fallback when a file cannot be rendered inside the terminal preview.

import { spawn } from "node:child_process";

export function openExternalPath(path: string): Promise<boolean> {
	const commands: Array<[string, string[]]> = process.platform === "darwin"
		? [["open", [path]]]
		: process.platform === "win32"
			? [["cmd", ["/c", "start", "", path]]]
			: [["xdg-open", [path]]];
	return new Promise((resolve) => {
		const [command, args] = commands[0]!;
		try {
			const child = spawn(command, args, { stdio: "ignore", detached: true, windowsHide: true });
			child.once("error", () => resolve(false));
			child.once("spawn", () => {
				child.unref();
				resolve(true);
			});
		} catch {
			resolve(false);
		}
	});
}
