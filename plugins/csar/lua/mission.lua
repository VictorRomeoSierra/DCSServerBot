local base = _G
dcsbot     = base.dcsbot
dcsbot.csarCampaignScopeVersion = 1

--[[
    Initialize the CSAR Events handlers.
]] --

-- function csar.onChatMessage(message, from)
--   log.write('DCSServerBot', log.DEBUG, 'CSAR: onChatMessage()')
-- 	local msg = {}
-- 	msg.command = 'CSAR'
-- 	msg.message = message
-- 	msg.from_id = net.get_player_info(from, 'id')
-- 	msg.from_name = net.get_player_info(from, 'name')
-- 	utils.sendBotTable(msg, config.CHAT_CHANNEL)
-- end

local _players = {}

function dcsbot.csarStatData(data)
	-- log.write('DCSServerBot', log.INFO, 'CSAR: csarStatData() (mission.lua)')
	local msg = {}
	msg.command = 'csarStatData'
	local json = net.lua2json(data)
	msg.data = json
	dcsbot.sendBotTable(msg)
end

function dcsbot.csarSavePersistentData(data)
	-- log.write('DCSServerBot', log.DEBUG, 'CSAR: savePersistentData() (mission.lua)')
	local msg = {}
	msg.command = 'csarSavePersistentData'
	local json = net.lua2json(data)
	msg.data = json
	msg.campaign = VRS and VRS.persistence and VRS.persistence.state and VRS.persistence.state.campaignName
	dcsbot.sendBotTable(msg)
end

function dcsbot.csarGetPersistentData(data)
	log.write('DCSServerBot', log.DEBUG, 'CSAR: getPersistentData() (mission.lua)')
	local msg = {}
	msg.command = 'csarGetPersistentData'
	local json = net.lua2json(data)
	msg.data = json
	msg.campaign = VRS and VRS.persistence and VRS.persistence.state and VRS.persistence.state.campaignName
	dcsbot.sendBotTable(msg)
end

function dcsbot._csarUpdatePersistentData(json, campaign)
	log.write('DCSServerBot', log.DEBUG, 'CSAR: _csarUpdatePersistentData() (mission.lua)')
	local current = VRS and VRS.persistence and VRS.persistence.state and VRS.persistence.state.campaignName
	if (current or (campaign and campaign ~= '')) and campaign ~= current then return end
	local lua = net.json2lua(json)
	csar.spawnCsar(lua)
end

function dcsbot._csarCampaignRestoreComplete(campaign)
	if csar and csar.persistenceRestoreComplete then
		csar.persistenceRestoreComplete(campaign)
	end
end

function dcsbot.rescuedPilot(playername, typename, pilotname)
	log.write('DCSServerBot', log.DEBUG, 'CSAR: rescuedPilot (mission.lua)')
	local msg = {}
	msg.command = 'rescuedPilot'
	msg.playername = playername
	msg.typename = typename
	msg.pilotname = pilotname
	dcsbot.sendBotTable(msg)
end

function dcsbot.csarGetLives(data)
	log.write('DCSServerBot', log.DEBUG, 'CSAR: csarGetLives() (mission.lua)')
	local msg = {}
	msg.command = 'csarGetLives'
	local json = net.lua2json(data)
	msg.data = json
	dcsbot.sendBotTable(msg)
end

function dcsbot._csarSetLives(json)
	log.write('DCSServerBot', log.DEBUG, 'CSAR: _csarSetLives() (mission.lua)')
	local lua = net.json2lua(json)
	csar.setLives(lua)
end

function dcsbot.blockSlot(playerName, typeName, block)
	log.write('DCSServerBot', log.DEBUG, 'CSAR: blockSlot() (mission.lua)')
	if playerName and typeName then
		local msg = {}
		msg.command = 'blockSlot'
		msg.playerName = playerName
		msg.typeName = typeName
		msg.block = block
		dcsbot.sendBotTable(msg)
	end
end

function dcsbot._blockSlot(playerName, typeName, block)
	log.write('DCSServerBot', log.DEBUG, 'CSAR: _blockSlot() (mission.lua)')
	csar.blockSlot(playerName, typeName, block) -- this better work
end

-- Don't call this function, it's for internal use only!
function dcsbot._setUserDiscord(user, discord)
	log.write('DCSServerBot', log.DEBUG, 'CSAR: _setUserDiscord() (mission.lua)')
    _players[user] = discord
end

function dcsbot.getUserDiscord(user)
	log.write('DCSServerBot', log.DEBUG, 'CSAR: getUserDiscord() (mission.lua)')
    return _players[user]
end

env.info("DCSServerBot - CSAR: mission.lua loaded.")