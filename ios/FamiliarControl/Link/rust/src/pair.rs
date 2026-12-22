// Copyright (c) 2026 Joseph Zhou and contributors. SPDX-License-Identifier: AGPL-3.0-only
// 出处：Poki https://github.com/JosssphZhou/poki @ 291a904c42930b7b6a5efd3e92235ce97ca07349，native/launcher/src/pair.rs。
//! On-device pairing (iOS 27): Poki plays the "pairable host". It listens on a TCP port, the app
//! advertises `_remotepairing-pairable-host._tcp` with the TXT records below (Bonjour, from Swift),
//! the person picks Poki in Settings and types the PIN Poki shows, and the result is an RPPairing file
//! the launcher then uses over the loopback. This is what StikPair does.

use idevice::remote_pairing::{PAIRABLE_HOST_SERVICE_TYPE, PairableHost, PairableHostInfo, RpPairingFile, RpPairingSocket};
use serde_json::{Value, json};
use std::{path::PathBuf, time::Duration};
use tokio::net::TcpListener;

pub struct PairConfig {
    pub host_name: String,
    pub out_path: PathBuf,
    /// Where to keep the host identity (alt_irk) so the phone recognizes Poki later.
    pub identity_path: Option<PathBuf>,
}

/// How long a pairing may wait for the person. On the phone, finding Poki in Settings and typing the
/// PIN took about three minutes; ten leave room for someone who gets lost in Settings. The app keeps
/// itself running with silent audio while it waits, so a pairing the person gave up on must end.
pub const PAIRING_LIMIT: Duration = Duration::from_secs(10 * 60);

/// Runs one pairing: `emit` gets `advertise` (what to publish over Bonjour), `pin`, then `paired` or
/// `failed`. Ends after one pairing, on error, or after `PAIRING_LIMIT`.
pub async fn run(config: PairConfig, emit: impl Fn(Value) + Send + Sync + 'static) {
    let detail = match tokio::time::timeout(PAIRING_LIMIT, pair(&config, &emit)).await {
        Ok(Ok(())) => return,
        Ok(Err(detail)) => detail,
        Err(_) => "Pairing was not finished in Settings within 10 minutes, so Poki stopped waiting. Tap Try again to pair.".into(),
    };
    emit(json!({"event": "failed", "detail": detail}));
}

async fn pair(config: &PairConfig, emit: &(impl Fn(Value) + Send + Sync)) -> Result<(), String> {
    let mut info = PairableHostInfo::generate(&config.host_name, "Mac17,7");
    if let Some(path) = &config.identity_path {
        if let Ok(bytes) = std::fs::read(path) {
            if bytes.len() == 16 {
                info.alt_irk.copy_from_slice(&bytes);
            }
        } else {
            let _ = std::fs::write(path, info.alt_irk);
        }
    }
    let mut file = RpPairingFile::generate(&config.host_name);
    let identifier = file.identifier().to_string();
    // Both IPv6 and IPv4 (a dual-stack socket on "::"): Settings may reach Poki over either.
    let listener = match TcpListener::bind(("::", 0)).await {
        Ok(l) => l,
        Err(_) => TcpListener::bind(("0.0.0.0", 0)).await.map_err(|e| format!("cannot listen for the phone: {e}"))?,
    };
    let port = listener.local_addr().map_err(|e| e.to_string())?.port();
    let txt: serde_json::Map<String, Value> = info.mdns_txt_records(&identifier).into_iter().map(|(k, v)| (k, Value::String(v))).collect();
    emit(json!({
        "event": "advertise",
        "service_type": PAIRABLE_HOST_SERVICE_TYPE.trim_end_matches(".local."),
        "instance": identifier,
        "port": port,
        "listening": listener.local_addr().map(|a| a.to_string()).unwrap_or_default(),
        "txt": txt,
    }));
    let (stream, peer) = listener.accept().await.map_err(|e| format!("the phone did not connect: {e}"))?;
    emit(json!({"event": "connected", "peer": peer.to_string()}));
    let mut host = PairableHost::new(RpPairingSocket::new_device(stream), info);
    host.accept(&mut file, |pin| {
        emit(json!({"event": "pin", "pin": pin}));
        async {}
    })
    .await
    .map_err(|e| format!("pairing failed: {e}"))?;
    let mut bytes = file.to_bytes();
    // Remember the name it was made with, for the requests that send it.
    if let Ok(mut dict) = plist::from_bytes::<plist::Dictionary>(&bytes) {
        dict.insert(crate::remote::SENDING_HOST_KEY.into(), config.host_name.clone().into());
        bytes.clear();
        let _ = plist::to_writer_xml(&mut bytes, &dict);
    }
    std::fs::write(&config.out_path, &bytes).map_err(|e| format!("cannot save the pairing file: {e}"))?;
    emit(json!({"event": "paired", "path": config.out_path.display().to_string()}));
    Ok(())
}
