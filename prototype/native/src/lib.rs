use crc32fast::Hasher;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList};
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};

const HEADER: u64 = 12;
const MAX_CHUNK: u64 = 64 * 1024 * 1024;

fn read_batch(path: &str, extents: &[(u64, u64, u32, u8)], segment_size: u64) -> Result<Vec<Vec<u8>>, String> {
    let mut file = File::open(path).map_err(|e| format!("segment read failed: {e}"))?;
    let mut output = Vec::with_capacity(extents.len());
    for &(off, len, expected_crc, expected_track) in extents {
        if off < HEADER || len > MAX_CHUNK || off.checked_add(len).map_or(true, |end| end > segment_size) {
            return Err("extent bounds invalid".into());
        }
        file.seek(SeekFrom::Start(off - HEADER))
            .map_err(|e| format!("segment seek failed: {e}"))?;
        let mut header = [0u8; 12];
        file.read_exact(&mut header)
            .map_err(|_| "chunk header truncated".to_string())?;
        let crc = u32::from_le_bytes(header[0..4].try_into().unwrap());
        let plen = u32::from_le_bytes(header[4..8].try_into().unwrap()) as u64;
        let track = header[8];
        if plen != len || plen > MAX_CHUNK {
            return Err("extent length mismatch".into());
        }
        if !(1..=4).contains(&track) || track != expected_track {
            return Err("track id mismatch".into());
        }
        if header[9] != 0 || u16::from_le_bytes(header[10..12].try_into().unwrap()) != 0 {
            return Err("unsupported chunk flags".into());
        }
        let mut payload = vec![0u8; plen as usize];
        file.read_exact(&mut payload)
            .map_err(|_| "payload truncated".to_string())?;
        let mut hasher = Hasher::new();
        hasher.update(&payload);
        if hasher.finalize() != crc || crc != expected_crc {
            return Err("crc mismatch".into());
        }
        output.push(payload);
    }
    Ok(output)
}

#[pyfunction]
fn read_extents<'py>(
    py: Python<'py>,
    path: String,
    extents: Vec<(u64, u64, u32, u8)>,
    segment_size: u64,
) -> PyResult<Bound<'py, PyList>> {
    let payloads = py
        .allow_threads(move || read_batch(&path, &extents, segment_size))
        .map_err(PyValueError::new_err)?;
    let items = payloads
        .iter()
        .map(|payload| PyBytes::new_bound(py, payload.as_slice()));
    Ok(PyList::new_bound(py, items))
}

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(read_extents, module)?)?;
    Ok(())
}
