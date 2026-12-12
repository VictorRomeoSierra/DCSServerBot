BEGIN;
LOCK TABLE csar_wounded IN EXCLUSIVE MODE;
DELETE FROM csar_wounded
WHERE server_name = :'server_name';
INSERT INTO csar_wounded
    (datestamp, id, coalition, country, pos, coordinates, unitname, typename,
     playername, ucid, freq, voice, server_name)
SELECT datestamp, id, coalition, country, pos, coordinates, unitname, typename,
       playername, ucid, freq, voice, server_name
FROM csar_wounded_campaign
WHERE server_name = :'server_name'
  AND campaign_id = :'campaign_id'
ON CONFLICT (id, server_name) DO UPDATE SET
    datestamp = EXCLUDED.datestamp,
    coalition = EXCLUDED.coalition,
    country = EXCLUDED.country,
    pos = EXCLUDED.pos,
    coordinates = EXCLUDED.coordinates,
    unitname = EXCLUDED.unitname,
    typename = EXCLUDED.typename,
    playername = EXCLUDED.playername,
    ucid = EXCLUDED.ucid,
    freq = EXCLUDED.freq,
    voice = EXCLUDED.voice;
COMMIT;
