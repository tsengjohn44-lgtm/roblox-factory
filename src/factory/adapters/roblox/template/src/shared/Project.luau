--!strict
local Project = {}

Project.name = "__GAME_NAME__"

function Project.status(side: string): string
	return `{Project.name} ready on {side}`
end

return table.freeze(Project)
