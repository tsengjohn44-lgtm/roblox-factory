--!strict
local shared = game:GetService("ReplicatedStorage"):WaitForChild("Shared")
local Project = require(shared:WaitForChild("Project"))

print(Project.status("client"))
