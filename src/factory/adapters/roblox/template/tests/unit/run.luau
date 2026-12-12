--!strict
local Project = require("../../src/shared/Project")

assert(Project.name == "__GAME_NAME__", "wrong project")
assert(Project.status("server") == Project.name .. " ready on server", "server status")
assert(Project.status("client") == Project.name .. " ready on client", "client status")
print("Unit tests passed")
