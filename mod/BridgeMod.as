package {
    import flash.display.Sprite;
    import flash.events.Event;
    import flash.events.IOErrorEvent;
    import flash.events.ProgressEvent;
    import flash.events.SecurityErrorEvent;
    import flash.events.TimerEvent;
    import flash.net.Socket;
    import flash.utils.Timer;
    import flash.utils.describeType;
    import heroclickerlib.CH2;

    /**
     * Python bridge for Clicker Heroes 2.
     *
     * Connects to a local Python server and answers newline-delimited JSON
     * requests. Paths are dotted and resolved from the CH2 class, e.g.
     * "currentCharacter.name".
     *
     *   {"id": 1, "cmd": "get",      "path": "currentCharacter.name"}
     *   {"id": 2, "cmd": "snapshot", "paths": ["a.b", "c.d"]}
     *   {"id": 3, "cmd": "describe", "path": "currentCharacter"}
     *   {"id": 4, "cmd": "call",     "path": "currentCharacter.someMethod", "args": [1]}
     *   {"id": 5, "cmd": "call",     "path": "currentCharacter.levelUpItem",
     *    "args": [{"$path": "currentCharacter.inventory.items.0"}, 10]}
     *   {"id": 6, "cmd": "set",      "path": "$game.constructor.playSpeed", "value": 5}
     *
     * An argument of the form {"$path": "..."} is replaced with the game
     * object at that path before the call.
     *
     * Every request gets back {"type": "result", "id": ..., "ok": bool, "value"|"error": ...}.
     * Requests run inside the socket event handler, which is on the game's
     * single AS3 thread, so there are no race conditions with game logic.
     */
    public class BridgeMod extends Sprite {
        public var MOD_INFO:Object = {
            "name": "Python Bridge",
            "description": "Lets a local Python process read game state and call game functions.",
            "version": 1,
            "author": "Tyler"
        };

        private static const HOST:String = "127.0.0.1";
        private static const PORT:int = 47823;
        private static const RECONNECT_MS:int = 2000;

        private var main:IdleHeroMain;  // the game object passed to onStartup
        private var socket:Socket;
        private var buffer:String = "";
        private var reconnectTimer:Timer;

        public function onStartup(game:IdleHeroMain):void {
            main = game;
            socket = new Socket();
            socket.addEventListener(Event.CONNECT, onConnect);
            socket.addEventListener(Event.CLOSE, onDisconnect);
            socket.addEventListener(IOErrorEvent.IO_ERROR, onDisconnect);
            socket.addEventListener(SecurityErrorEvent.SECURITY_ERROR, onDisconnect);
            socket.addEventListener(ProgressEvent.SOCKET_DATA, onData);

            reconnectTimer = new Timer(RECONNECT_MS, 1);
            reconnectTimer.addEventListener(TimerEvent.TIMER_COMPLETE, onReconnectTimer);

            connect();
        }

        // ---- connection management -------------------------------------

        private function connect():void {
            try {
                socket.connect(HOST, PORT);
            } catch (e:Error) {
                scheduleReconnect();
            }
        }

        private function onConnect(e:Event):void {
            buffer = "";
            send({ "type": "hello", "mod": MOD_INFO["name"], "version": MOD_INFO["version"] });
        }

        private function onDisconnect(e:Event):void {
            buffer = "";
            try { socket.close(); } catch (err:Error) {}
            scheduleReconnect();
        }

        private function scheduleReconnect():void {
            if (!reconnectTimer.running) {
                reconnectTimer.reset();
                reconnectTimer.start();
            }
        }

        private function onReconnectTimer(e:TimerEvent):void {
            connect();
        }

        // ---- framing ----------------------------------------------------

        private function onData(e:ProgressEvent):void {
            // Python sends ASCII-only JSON (json.dumps default), so splitting
            // a UTF-8 character across packets is not a concern.
            buffer += socket.readUTFBytes(socket.bytesAvailable);
            var idx:int;
            while ((idx = buffer.indexOf("\n")) >= 0) {
                var line:String = buffer.substr(0, idx);
                buffer = buffer.substr(idx + 1);
                if (line.length > 0) handleLine(line);
            }
        }

        private function send(obj:Object):void {
            if (!socket.connected) return;
            socket.writeUTFBytes(JSON.stringify(obj) + "\n");
            socket.flush();
        }

        // ---- request handling -------------------------------------------

        private function handleLine(line:String):void {
            var msg:Object = null;
            try {
                msg = JSON.parse(line);
                send({ "type": "result", "id": msg.id, "ok": true, "value": dispatch(msg) });
            } catch (e:Error) {
                send({ "type": "result", "id": msg ? msg.id : null, "ok": false, "error": e.message });
            }
        }

        private function dispatch(msg:Object):* {
            switch (msg.cmd) {
                case "ping":
                    return "pong";

                case "get":
                    return toSafe(resolve(String(msg.path)));

                case "snapshot":
                    var out:Object = {};
                    for each (var p:String in msg.paths) {
                        try { out[p] = toSafe(resolve(p)); }
                        catch (e:Error) { out[p] = null; }
                    }
                    return out;

                case "describe":
                    // Dumps every public variable, accessor and method of the
                    // object as XML: the fastest way to learn the game's API.
                    return describeType(resolve(String(msg.path))).toXMLString();

                case "call":
                    var parts:Array = String(msg.path).split(".");
                    var methodName:String = parts.pop();
                    var target:* = resolveParts(parts);
                    var fn:Function = target[methodName] as Function;
                    if (fn == null) throw new Error("not a function: " + msg.path);
                    // JSON can only carry numbers, strings, booleans, etc. An
                    // argument like {"$path": "currentCharacter.inventory.items.0"}
                    // is replaced with the actual game object at that path, so
                    // Python can pass things like an Item to levelUpItem.
                    var args:Array = [];
                    for each (var a:* in (msg.args || [])) {
                        args.push(a is Object && a.hasOwnProperty("$path") ? resolve(String(a["$path"])) : a);
                    }
                    return toSafe(fn.apply(target, args));

                case "set":
                    // Assign a JSON value (number, string, boolean) to a property.
                    var setParts:Array = String(msg.path).split(".");
                    var propName:String = setParts.pop();
                    var holder:* = resolveParts(setParts);
                    if (holder == null) throw new Error("null before '" + propName + "'");
                    holder[propName] = msg.value;
                    return toSafe(holder[propName]);

                default:
                    throw new Error("unknown cmd: " + msg.cmd);
            }
        }

        private function resolve(path:String):* {
            return resolveParts(path.length > 0 ? path.split(".") : []);
        }

        private function resolveParts(parts:Array):* {
            var obj:* = CH2;
            if (parts.length > 0 && parts[0] == "$game") {
                obj = main;
                parts = parts.slice(1);
            }
            for each (var part:String in parts) {
                if (obj == null) throw new Error("null before '" + part + "'");
                obj = obj[part]; // throws ReferenceError if the property doesn't exist
            }
            return obj;
        }

        // Converts game values into something JSON.stringify can handle.
        // Big numbers and other objects fall back to their toString().
        private function toSafe(v:*):* {
            if (v == null) return null;
            if (v is Number || v is String || v is Boolean) return v;
            if (v is Array) {
                var arr:Array = [];
                for each (var x:* in v) arr.push(toSafe(x));
                return arr;
            }
            return String(v);
        }
    }
}
