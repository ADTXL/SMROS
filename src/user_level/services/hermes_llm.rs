//! One bounded, stateless model turn over the QEMU user-network gateway.
//! The bridge can request a snapshot, never a shell command or a file path.
use super::hermes_agent::{HermesAgentError, ToolCallResult};
use super::{fxfs, net};
use crate::kernel_lowlevel::{memory::PageFrameAllocator, smp, timer};
use alloc::{format, string::String, vec, vec::Vec};

const PORT: u16 = 7071;
const MAX_CALLS: usize = 4;
type Result<T> = core::result::Result<T, HermesAgentError>;

fn snapshot(name: &str) -> Result<ToolCallResult> {
    let (name, output) = match name {
        "meminfo" => {
            let kib = crate::kernel_lowlevel::memory::PAGE_SIZE / 1024;
            (
                "meminfo",
                format!(
                    "total_kib={} used_kib={} free_kib={}",
                    PageFrameAllocator::total_pages() * kib,
                    PageFrameAllocator::allocated_pages() * kib,
                    PageFrameAllocator::free_pages() * kib
                ),
            )
        }
        "uptime" => (
            "uptime",
            format!(
                "uptime_seconds={}",
                timer::get_nanoseconds() / 1_000_000_000
            ),
        ),
        "cpuinfo" => (
            "cpuinfo",
            format!(
                "arch={} online_cpus={}",
                crate::kernel_lowlevel::drivers::architecture_name(),
                smp::online_cpu_count()
            ),
        ),
        "fxfs" => {
            let stats = fxfs::stats();
            (
                "fxfs",
                format!(
                    "mounted={} files={} directories={} block_bytes={}",
                    stats.mounted, stats.files, stats.directories, stats.block_bytes
                ),
            )
        }
        _ => return Err(HermesAgentError::Host("tool denied")),
    };
    Ok(ToolCallResult { name, output })
}

fn send(socket: &mut net::TcpSocket, line: &str) -> Result<()> {
    match socket.write(line.as_bytes()) {
        Ok(n) if n == line.len() => Ok(()),
        _ => Err(HermesAgentError::Host("bridge write failed")),
    }
}

// The network stack may return a partial line or a timeout while the host
// generates tokens. There is exactly one reply per request, no pipelining.
fn receive<'a>(socket: &mut net::TcpSocket, buf: &'a mut [u8], deadline: u64) -> Result<&'a str> {
    let mut used = 0;
    while timer::get_nanoseconds() < deadline {
        match socket.read_short(&mut buf[used..]) {
            Ok(0) => return Err(HermesAgentError::Host("bridge closed")),
            Ok(n) => used += n,
            Err(net::NetError::Timeout) => continue,
            Err(_) => return Err(HermesAgentError::Host("bridge read failed")),
        }
        if buf[used - 1] == b'\n' {
            return core::str::from_utf8(&buf[..used - 1])
                .ok()
                .filter(|s| !s.chars().any(char::is_control))
                .ok_or(HermesAgentError::Host("invalid bridge frame"));
        }
        if used == buf.len() {
            return Err(HermesAgentError::Host("bridge response too long"));
        }
    }
    Err(HermesAgentError::Host("model timeout"))
}

pub(super) fn ask(prompt: &str) -> Result<(String, Vec<ToolCallResult>)> {
    if prompt.trim().is_empty() || prompt.len() > 1000 || prompt.chars().any(char::is_control) {
        return Err(HermesAgentError::Host("invalid prompt"));
    }
    let start = timer::get_nanoseconds();
    net::wait_until_ready(start.saturating_add(2_000_000_000))
        .map_err(|_| HermesAgentError::Host("VirtIO network unavailable"))?;
    let mut socket = net::tcp_connect(net::NetworkSocketAddr {
        ip: net::QEMU_USER_GATEWAY,
        port: PORT,
    })
    .map_err(|_| {
        HermesAgentError::Host("bridge offline, start make hermes-local or make hermes-bridge")
    })?;
    send(&mut socket, &format!("ASK1 {}\n", prompt))?;
    let deadline = start.saturating_add(100_000_000_000);
    let mut buf = vec![0u8; 4096];
    let mut tools: Vec<ToolCallResult> = Vec::new();
    loop {
        let reply = receive(&mut socket, &mut buf, deadline)?;
        if let Some(name) = reply.strip_prefix("CALL ") {
            if tools.len() >= MAX_CALLS || tools.iter().any(|tool| tool.name == name) {
                return Err(HermesAgentError::Host("repeated or excessive tool calls"));
            }
            let tool = snapshot(name)?;
            send(&mut socket, &format!("RESULT {}\n", tool.output))?;
            tools.push(tool);
        } else if let Some((model, text)) =
            reply.strip_prefix("OK ").and_then(|s| s.split_once(' '))
        {
            if model.is_empty() || model.len() > 128 || text.trim().is_empty() {
                return Err(HermesAgentError::Host("invalid model answer"));
            }
            let _ = socket.close();
            return Ok((format!("[{}] {}", model, text), tools));
        } else {
            return Err(HermesAgentError::Host(match reply {
                "ERR denied" => "model requested an unsupported tool or arguments",
                "ERR limit" => "model tool call limit reached",
                "ERR provider-unavailable" => "model endpoint unavailable",
                "ERR incomplete" => "model response incomplete",
                "ERR timeout" => "model timeout",
                "ERR http-401" | "ERR http-403" => "model authentication failed",
                "ERR http-404" => "check host model name and endpoint",
                s if s.starts_with("ERR http-") => "model HTTP error",
                _ => "invalid model or bridge response",
            }));
        }
    }
}
