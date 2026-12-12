--!strict
-- A headless task can require ModuleScripts. It does not run normal startup scripts.
local shared = game:GetService("ReplicatedStorage").Shared
local Project = require(shared.Project)
local server = game:GetService("ServerScriptService").Server
local client = game:GetService("StarterPlayer").StarterPlayerScripts.Client

assert(Project.name == "__GAME_NAME__", "wrong place revision")
assert(server:IsA("Script"), "missing server entry point")
assert(client:IsA("LocalScript"), "missing client entry point")
assert(workspace.Spawn:IsA("SpawnLocation") and workspace.Spawn.Anchored, "invalid spawn")

return "factory-engine-ok"
