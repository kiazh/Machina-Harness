Use the existing Swift bundle script and managed service. Build in a temporary directory, verify the signed bundle, and deploy it to the user's Applications directory. Keep a previous bundle available for rollback until launch succeeds.

The signed app records the chosen Machina executable and the locations of its environment file and local credential. Setup never embeds credential values. Apple presents its developer tools or privacy consent when required.
