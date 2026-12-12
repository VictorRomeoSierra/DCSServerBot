local restored = 0
local environment = {
    dcsbot = {},
    VRS = { persistence = { state = { campaignName = "rolling thunder" } } },
    csar = { spawnCsar = function() restored = restored + 1 end },
    net = { json2lua = function() return {} end },
    log = { write = function() end, DEBUG = 1 },
    env = { info = function() end },
}
environment._G = environment
setmetatable(environment, { __index = _G })
local source = assert(io.open("plugins/csar/lua/mission.lua", "rb"))
local text = source:read("*a")
source:close()
local fn
if setfenv then
    fn = assert(loadstring(text))
    setfenv(fn, environment)
else
    fn = assert(load(text, "CSAR mission", "t", environment))
end
fn()
environment.dcsbot._csarUpdatePersistentData("{}", "chevaliers rising")
environment.dcsbot._csarUpdatePersistentData("{}", "")
assert(restored == 0)
environment.dcsbot._csarUpdatePersistentData("{}", "rolling thunder")
assert(restored == 1)
environment.VRS = nil
environment.dcsbot._csarUpdatePersistentData("{}", "")
assert(restored == 2)
print("PASS: CSAR mission rejects stale and unscoped campaign restores")