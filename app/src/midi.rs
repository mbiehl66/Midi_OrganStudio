//! MIDI inputs and outputs. All of them are kept open, and a device that is plugged in later is found within a second.

use midir::{Ignore, MidiInput, MidiInputConnection, MidiOutput, MidiOutputConnection};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

const CLIENT: &str = "MIDI Organ Studio";
/// A pair of ports for tests: what is sent to it comes back.
const LOOP: &str = "test-loop";

struct Port {
    name: String,
    error: String,
}

#[derive(Default)]
struct Ports {
    inputs: HashMap<String, (Port, Option<MidiInputConnection<()>>)>,
    outputs: HashMap<String, (Port, Option<MidiOutputConnection>)>,
}

type Emit = Arc<dyn Fn(Value) + Send + Sync>;

pub struct Midi {
    ports: Mutex<Ports>,
    emit: Emit,
    test: bool,
}

impl Midi {
    pub fn start(emit: Emit, test: bool) -> Arc<Midi> {
        let midi = Arc::new(Midi { ports: Mutex::default(), emit, test });
        midi.scan();
        let run = midi.clone();
        std::thread::spawn(move || loop {
            std::thread::sleep(Duration::from_secs(1));
            if run.scan() {
                (run.emit)(run.list());
            }
        });
        midi
    }

    pub fn list(&self) -> Value {
        let p = self.ports.lock().unwrap();
        let show = |id: &String, port: &Port| json!({"id": id, "name": port.name, "error": port.error});
        let mut inputs: Vec<Value> = p.inputs.iter().map(|(id, (port, _))| show(id, port)).collect();
        let mut outputs: Vec<Value> = p.outputs.iter().map(|(id, (port, _))| show(id, port)).collect();
        if self.test {
            for list in [&mut inputs, &mut outputs] {
                list.push(json!({"id": LOOP, "name": "Test loop", "error": ""}));
            }
        }
        for list in [&mut inputs, &mut outputs] {
            list.sort_by_key(|v| (v["name"].to_string(), v["id"].to_string()));
        }
        json!({"type": "ports", "inputs": inputs, "outputs": outputs})
    }

    /// Follows the devices that come and go. True when something changed.
    fn scan(&self) -> bool {
        let mut changed = false;
        let mut p = self.ports.lock().unwrap();
        if let Ok(finder) = MidiInput::new(CLIENT) {
            let found: Vec<_> = finder.ports().into_iter().filter_map(|x| Some((x.id(), finder.port_name(&x).ok()?, x))).filter(|x| !x.1.contains(CLIENT)).collect();
            let before = p.inputs.len();
            p.inputs.retain(|id, _| found.iter().any(|f| f.0 == *id));
            changed |= p.inputs.len() != before;
            for (id, name, port) in found {
                // A port that could not be opened is tried again.
                if p.inputs.get(&id).is_some_and(|(_, open)| open.is_some()) {
                    continue;
                }
                let (emit, from) = (self.emit.clone(), id.clone());
                let open = MidiInput::new(CLIENT).map_err(|e| e.to_string()).and_then(|mut input| {
                    input.ignore(Ignore::None);
                    input.connect(&port, CLIENT, move |_, data, _| emit(json!({"type": "midi", "port": from, "data": data})), ()).map_err(|e| e.to_string())
                });
                let error = open.as_ref().err().cloned().unwrap_or_default();
                changed |= p.inputs.get(&id).is_none_or(|(old, _)| old.error != error);
                p.inputs.insert(id, (Port { name, error }, open.ok()));
            }
        }
        if let Ok(finder) = MidiOutput::new(CLIENT) {
            let found: Vec<_> = finder.ports().into_iter().filter_map(|x| Some((x.id(), finder.port_name(&x).ok()?, x))).filter(|x| !x.1.contains(CLIENT)).collect();
            let before = p.outputs.len();
            p.outputs.retain(|id, _| found.iter().any(|f| f.0 == *id));
            changed |= p.outputs.len() != before;
            for (id, name, port) in found {
                if p.outputs.get(&id).is_some_and(|(_, open)| open.is_some()) {
                    continue;
                }
                let open = MidiOutput::new(CLIENT).map_err(|e| e.to_string()).and_then(|output| output.connect(&port, CLIENT).map_err(|e| e.to_string()));
                let error = open.as_ref().err().cloned().unwrap_or_default();
                changed |= p.outputs.get(&id).is_none_or(|(old, _)| old.error != error);
                p.outputs.insert(id, (Port { name, error }, open.ok()));
            }
        }
        changed
    }

    pub fn send(&self, id: &str, data: &[u8]) {
        if self.test && id == LOOP {
            (self.emit)(json!({"type": "midi", "port": LOOP, "data": data}));
            return;
        }
        let mut p = self.ports.lock().unwrap();
        let error = match p.outputs.get_mut(id) {
            Some((_, Some(open))) => open.send(data).err().map(|e| e.to_string()),
            _ => Some("This output is not connected.".into()),
        };
        if let Some(error) = error {
            (self.emit)(json!({"type": "sendError", "port": id, "error": error}));
        }
    }
}

/// What goes out of one virtual port arrives, and what arrives at another is heard. Runs on a Mac, where such ports exist.
#[cfg(all(test, target_os = "macos"))]
mod tests {
    use super::*;
    use midir::os::unix::{VirtualInput, VirtualOutput};
    use std::sync::mpsc;

    #[test]
    fn plays_to_an_instrument_and_hears_it() {
        let (heard, organ) = mpsc::channel();
        let mut stops = MidiInput::new("Test organ").unwrap();
        stops.ignore(Ignore::None);
        let _in = stops.create_virtual("Test organ in", move |_, data, _| heard.send(data.to_vec()).unwrap(), ()).unwrap();
        let mut keys = MidiOutput::new("Test organ").unwrap().create_virtual("Test organ out").unwrap();
        let (emit, page) = mpsc::channel();
        let emit = Mutex::new(emit);
        let midi = Midi::start(Arc::new(move |v| emit.lock().unwrap().send(v).unwrap()), false);
        let list = midi.list();
        let id = |side: &str, name: &str| list[side].as_array().unwrap().iter().find(|p| p["name"].as_str().unwrap().contains(name)).unwrap()["id"].as_str().unwrap().to_string();
        midi.send(&id("outputs", "Test organ in"), &[0x91, 60, 100]);
        midi.send(&id("outputs", "Test organ in"), &[0xf0, 0x7d, 1, 2, 3, 0xf7]);
        assert_eq!(organ.recv_timeout(Duration::from_secs(2)).unwrap(), [0x91, 60, 100]);
        assert_eq!(organ.recv_timeout(Duration::from_secs(2)).unwrap(), [0xf0, 0x7d, 1, 2, 3, 0xf7]);
        keys.send(&[0x90, 64, 90]).unwrap();
        let input = id("inputs", "Test organ out");
        loop {
            let m = page.recv_timeout(Duration::from_secs(2)).expect("the key did not arrive");
            if m["port"] == json!(input) {
                assert_eq!(m["data"], json!([0x90, 64, 90]));
                break;
            }
        }
    }
}
