use AppleScript version "2.4"
use framework "Foundation"
use framework "AppKit"
use framework "CoreLocation"
use framework "CoreWLAN"
use scripting additions

property dataFolder : "/Library/Application Support/XrayProxyManager/data/"
property locationManager : missing value
property askedPermission : false
property lastFolderRequest : ""

on run
    set locationManager to current application's CLLocationManager's alloc()'s init()
    locationManager's setDelegate:me
    my openLogFolderIfRequested()
    my updateWifi()
end run

on idle
    my openLogFolderIfRequested()
    my updateWifi()
    return 2
end idle

on quit
    if locationManager is not missing value then locationManager's setDelegate:(missing value)
    set locationManager to missing value
    set askedPermission to false
    continue quit
end quit

on openLogFolderIfRequested()
    try
        set requestBytes to current application's NSData's dataWithContentsOfFile:(dataFolder & "open-logs-request.json")
        if requestBytes is missing value then return
        set requestData to current application's NSJSONSerialization's JSONObjectWithData:requestBytes options:0 |error|:(missing value)
        if requestData is missing value then return
        set requestID to (requestData's objectForKey:"id") as text
        if requestID is lastFolderRequest then return
        set lastFolderRequest to requestID
        set stamp to (requestData's objectForKey:"requested_at") as real
        set age to (current application's NSDate's |date|()'s timeIntervalSince1970()) - stamp
        if age < 0 or age > 10 then return
        set folderURL to current application's NSURL's fileURLWithPath:"/Library/Application Support/XrayProxyManager/logs" isDirectory:true
        set opened to current application's NSWorkspace's sharedWorkspace()'s openURL:folderURL
        set reply to current application's NSMutableDictionary's dictionary()
        reply's setObject:requestID forKey:"id"
        reply's setObject:opened forKey:"ok"
        set jsonBytes to current application's NSJSONSerialization's dataWithJSONObject:reply options:0 |error|:(missing value)
        jsonBytes's writeToFile:(dataFolder & "open-logs-response.json") atomically:true
    end try
end openLogFolderIfRequested

on locationManagerDidChangeAuthorization:sender
    -- The idle handler publishes the new authorization state on its next tick.
end locationManagerDidChangeAuthorization:

on locationManager:sender didChangeAuthorizationStatus:newStatus
end locationManager:didChangeAuthorizationStatus:

on writeSnapshot:isEnabled available:isAvailable names:networkNames problem:problemText
    set report to current application's NSMutableDictionary's dictionary()
    report's setObject:isEnabled forKey:"enabled"
    report's setObject:isAvailable forKey:"available"
    report's setObject:networkNames forKey:"ssids"
    report's setObject:problemText forKey:"error"
    report's setObject:(current application's NSDate's |date|()'s timeIntervalSince1970()) forKey:"updated_at"
    set jsonBytes to current application's NSJSONSerialization's dataWithJSONObject:report options:0 |error|:(missing value)
    if jsonBytes is not missing value then
        jsonBytes's writeToFile:(dataFolder & "wifi-status.json") atomically:true
    end if
end writeSnapshot:available:names:problem:

on updateWifi()
    try
        set requestBytes to current application's NSData's dataWithContentsOfFile:(dataFolder & "wifi-request.json")
        if requestBytes is missing value then return
        set requestData to current application's NSJSONSerialization's JSONObjectWithData:requestBytes options:0 |error|:(missing value)
        if requestData is missing value then return
        set enabledValue to requestData's objectForKey:"enabled"
        if enabledValue is missing value then return
        if not (enabledValue as boolean) then
            my writeSnapshot:false available:true names:{} problem:""
            return
        end if
        if not (current application's CLLocationManager's locationServicesEnabled() as boolean) then
            my writeSnapshot:true available:false names:{} problem:"Включите службы геолокации macOS и доступ для XPM"
            return
        end if
        set authStatus to locationManager's authorizationStatus() as integer
        if authStatus is 0 then
            if not askedPermission then
                set askedPermission to true
                locationManager's requestWhenInUseAuthorization()
            end if
            my writeSnapshot:true available:false names:{} problem:"Разрешите геолокацию для XPM в системном запросе macOS"
            return
        end if
        if authStatus is not 3 and authStatus is not 4 then
            my writeSnapshot:true available:false names:{} problem:"Разрешите XPM доступ к геолокации: Системные настройки → Конфиденциальность и безопасность → Службы геолокации"
            return
        end if
        set wifiClient to current application's CWWiFiClient's sharedWiFiClient()
        set interfaces to wifiClient's interfaces()
        if interfaces is missing value then
            my writeSnapshot:true available:false names:{} problem:"CoreWLAN не вернул список Wi-Fi-интерфейсов"
            return
        end if
        set networkNames to current application's NSMutableArray's array()
        repeat with interfaceItem in (interfaces as list)
            set wifiInterface to contents of interfaceItem
            if (wifiInterface's powerOn() as boolean) then
                set networkName to wifiInterface's ssid()
                if networkName is not missing value then
                    if (networkName's |length|() as integer) > 0 then networkNames's addObject:networkName
                else
                    -- An associated interface without a readable SSID is not
                    -- proof of disconnection. Treat it as unavailable.
                    if (wifiInterface's interfaceMode() as integer) is not 0 then
                        my writeSnapshot:true available:false names:{} problem:"macOS не предоставила имя подключённой Wi-Fi-сети; проверьте разрешение на геолокацию"
                        return
                    end if
                end if
            end if
        end repeat
        my writeSnapshot:true available:true names:networkNames problem:""
    on error problemText
        try
            my writeSnapshot:true available:false names:{} problem:("Ошибка Wi-Fi-помощника: " & problemText)
        end try
    end try
end updateWifi
