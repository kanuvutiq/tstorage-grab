local urlparse = require("socket.url")
local http = require("socket.http")
local https = require("ssl.https")
local cjson = require("cjson")

local item_dir = os.getenv("item_dir")
local warc_file_base = os.getenv("warc_file_base")
local item_map_raw = os.getenv("item_map") or "{}"
local ok_map, item_map = pcall(cjson.decode, item_map_raw)
if not ok_map or type(item_map) ~= "table" then
  item_map = {}
end

local item_type = nil
local item_value = nil
local item_name = nil

local downloaded = {}
local addedtolist = {}
local abortgrab = false
local killgrab = false
local bad_items = {}
local retry_url = false
local seen_users = {}

abort_item = function(item)
  abortgrab = true
  if not item then
    item = item_name
  end
  if item and not bad_items[item] then
    io.stdout:write("Aborting item " .. tostring(item) .. ".\n")
    io.stdout:flush()
    bad_items[item] = true
  end
end

read_file = function(file)
  if file then
    local f = io.open(file, "rb")
    if not f then
      return nil
    end
    local data = f:read("*all")
    f:close()
    return data
  end
  return nil
end

processed = function(url)
  return downloaded[url] or addedtolist[url] or false
end

find_item = function(url)
  if item_map[url] then
    local raw = item_map[url]
    local itype, val = string.match(raw, "^(file|user):([A-Za-z0-9_.%-]+)$")
    if itype and val then
      return {["type"] = itype, ["value"] = val, ["raw"] = raw}
    end
  end
  local uname = string.match(url, "^https?://tstorage%.info/users/([A-Za-z0-9_.%-]+)")
  if uname then
    return {["type"] = "user", ["value"] = uname, ["raw"] = "user:" .. uname}
  end
  local code = string.match(url, "^https?://tstorage%.info/([A-Za-z0-9]+)$")
  if code and code ~= "download" and code ~= "catalogue" then
    return {["type"] = "file", ["value"] = code, ["raw"] = "file:" .. code}
  end
  return nil
end

set_item = function(url)
  local found = find_item(url)
  if found then
    item_type = found["type"]
    item_value = found["value"]
    if found["raw"] ~= item_name then
      abortgrab = false
      retry_url = false
      item_name = found["raw"]
      print("Archiving item " .. item_name)
    end
  end
end

allowed = function(url, parenturl)
  if not url or string.match(url, "^mailto:") or string.match(url, "^javascript:") then
    return false
  end
  local host = string.match(url, "^https?://([^/:]+)")
  if not host then
    return false
  end
  host = string.lower(host)
  return host == "tstorage.info" or string.match(host, "%.tstorage%.info$") ~= nil
end

wget.callbacks.download_child_p = function(urlpos, parent, depth, start_url_parsed, iri, verdict, reason)
  return false
end

local function is_not_found_html(html)
  local low = string.lower(html or "")
  return string.find(low, "not found", 1, true) ~= nil
      or string.find(low, "file was deleted", 1, true) ~= nil
end

wget.callbacks.get_urls = function(file, url, is_css, iri)
  local urls = {}
  downloaded[url] = true
  if abortgrab then
    return urls
  end

  local html = read_file(file)
  if not html or #html == 0 then
    return urls
  end

  -- /download page (after 302 from /<code>)
  if string.match(url, "^https?://tstorage%.info/download$") then
    if is_not_found_html(html) then
      return urls
    end
    local low = string.lower(html)
    if string.find(low, "captcha", 1, true) then
      return urls
    end

    local code = string.match(html, '<input[^>]*name="id"[^>]*value="([A-Za-z0-9]+)"')
                 or item_value
    local uploader = string.match(html, '<a href="https://tstorage%.info/users/([^"]+)"')
    if uploader and not seen_users[uploader] then
      seen_users[uploader] = true
      local u_url = "https://tstorage.info/users/" .. uploader
      if not processed(u_url) then
        addedtolist[u_url] = true
        table.insert(urls, {url = u_url})
      end
    end

    if code and code ~= "" then
      local body_data = "op=download2&id=" .. code .. "&rand=&referer=&method_free=&method_premium="
      table.insert(urls, {
        url = "https://tstorage.info/download",
        method = "POST",
        body_data = body_data,
        headers = {
          ["Referer"] = "https://tstorage.info/download",
          ["Content-Type"] = "application/x-www-form-urlencoded",
          ["Cookie"] = "file_code=" .. code,
        }
      })
    end
  end

  return urls
end

wget.callbacks.write_to_warc = function(url, http_stat)
  local status_code = http_stat["statcode"]
  local url_str = url["url"]
  set_item(url_str)
  if not item_name then
    abort_item()
    return false
  end

  if status_code == 404 or status_code == 410 then
    retry_url = false
    return false
  end
  if status_code == 429 or status_code >= 500 or status_code == 0 then
    retry_url = true
    return false
  end
  if status_code ~= 200 then
    return false
  end

  if string.match(url_str, "^https?://tstorage%.info/download$") or string.match(url_str, "^https?://tstorage%.info/users/") then
    local html = read_file(http_stat["local_file"]) or ""
    if is_not_found_html(html) then
      retry_url = false
      return false
    end
  end

  retry_url = false
  return true
end

wget.callbacks.httploop_result = function(url, err, http_stat)
  local status_code = http_stat["statcode"]
  local url_str = url["url"]
  if killgrab then
    return wget.actions.ABORT
  end
  set_item(url_str)
  if abortgrab then
    return wget.actions.ABORT
  end
  if retry_url or status_code == 0 or status_code == 429 or status_code >= 500 then
    retry_url = false
    os.execute("sleep 3")
    abort_item()
    return wget.actions.ABORT
  end
  downloaded[url_str] = true
  return wget.actions.NOTHING
end

wget.callbacks.finish = function(start_time, end_time, wall_time, numurls, total_downloaded_bytes, total_multi_items)
  local bad_items_file = item_dir .. "/" .. warc_file_base .. "_bad-items.txt"
  local f = io.open(bad_items_file, "w")
  if f then
    for k, _ in pairs(bad_items) do
      f:write(k .. "\n")
    end
    f:close()
  end
end

wget.callbacks.before_exit = function(exit_status, exit_status_string)
  if killgrab then
    return wget.exits.IO_FAIL
  end
  return exit_status
end
