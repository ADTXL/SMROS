fn repo_file(rel: &str) -> String {
    std::fs::read_to_string(
        std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../..")
            .join(rel),
    )
    .unwrap_or_else(|error| panic!("read {rel}: {error}"))
}

fn method_body(source: &str, name: &str) -> String {
    let needle = format!("fn {name}(");
    let start = source
        .find(&needle)
        .unwrap_or_else(|| panic!("missing {name}"));
    let open = source[start..].find('{').unwrap() + start;
    let mut depth = 0usize;
    for (offset, byte) in source.as_bytes()[open..].iter().copied().enumerate() {
        match byte {
            b'{' => depth += 1,
            b'}' => {
                depth -= 1;
                if depth == 0 {
                    return source[open + 1..open + offset].to_string();
                }
            }
            _ => {}
        }
    }
    panic!("unclosed {name}");
}

#[test]
fn handle_namespace_wrappers_are_single_macro_calls() {
    let source = repo_file("src/syscall/handle_namespace.rs");
    for name in ["lookup", "close", "insert_encoded", "free_slots"] {
        let body = method_body(&source, name);
        assert_eq!(body.matches("smros_hns_").count(), 1, "{name}");
        assert!(body.contains("smros_plain_expr"), "{name}");
        for token in ["while ", "for ", "loop", "if ", "match "] {
            assert!(!body.contains(token), "{name} contains {token}");
        }
    }
    for name in ["transfer_to", "transfer_within"] {
        let body = method_body(&source, name);
        assert!(
            body.contains("smros_hns_transfer") && body.contains("check_body!"),
            "{name}"
        );
        assert!(body.contains("commit_body!"), "{name}");
        assert_eq!(body.matches("smros_plain_expr").count(), 2, "{name}");
        for token in ["while ", "for ", "loop", "if ", "match "] {
            assert!(!body.contains(token), "{name} contains {token}");
        }
    }
}

#[test]
fn handle_namespace_shared_file_is_inside_verus() {
    let source = repo_file("verification/syscall/src/lib.rs");
    let verus_at = source.find("verus!").expect("verus!");
    let needle = "include!(\"../../../src/syscall/handle_namespace_logic_shared.rs\");";
    assert!(
        source[verus_at..].contains(needle),
        "shared include must appear after verus!"
    );
}

#[test]
fn handle_namespace_shared_file_has_no_methods() {
    let source = repo_file("src/syscall/handle_namespace_logic_shared.rs");
    assert!(!source.contains("impl<"));
    assert!(!source.contains("fn "));
}

fn ensures_of(source: &str, name: &str) -> String {
    let needle = format!("fn {name}");
    let start = source
        .find(&needle)
        .unwrap_or_else(|| panic!("missing {name}"));
    let ens = source[start..]
        .find("ensures")
        .unwrap_or_else(|| panic!("{name} has no ensures"))
        + start;
    let open = source[ens..]
        .find('{')
        .unwrap_or_else(|| panic!("{name} has no body"))
        + ens;
    source[ens..open].to_string()
}

#[test]
fn hns_mutating_ops_ensure_evolves() {
    let source = repo_file("verification/syscall/src/lib.rs");
    for name in [
        "verified_hns_close",
        "verified_hns_insert",
        "verified_hns_transfer_commit",
        "verified_hns_transfer_to",
        "verified_hns_transfer_within",
    ] {
        let ensures = ensures_of(&source, name);
        assert!(
            ensures.contains("hns_evolves("),
            "{name} ensures must mention hns_evolves(: {ensures}"
        );
    }
}

// syscall.rs includes HandleNamespace in its own module, so even its private
// slots field is accessible there. Check tokens (including macro arguments),
// not comments, string literals or identifiers such as slots_grew.
fn slot_readers(source: &str) -> Result<usize, usize> {
    use proc_macro2::{Delimiter, TokenStream, TokenTree::*};

    // Only a direct binding from one of the two audit functions is known to
    // contain an integer count. Other receivers, including aliases, fail closed.
    fn scan(stream: TokenStream, inherited: &[proc_macro2::Ident]) -> Result<usize, usize> {
        let tokens: Vec<_> = stream.into_iter().collect();
        let mut audits = inherited.to_vec();
        let mut readers = 0;
        for (i, token) in tokens.iter().enumerate() {
            if let Group(group) = token {
                readers += scan(group.stream(), &audits)?;
            }
            if matches!(token, Ident(kw) if kw == "let") {
                // Forget shadowed names, including `let mut name` and typed bindings.
                for binding in &tokens[i + 1..] {
                    match binding {
                        Punct(p) if matches!(p.as_char(), '=' | ';' | ':') => break,
                        Ident(name) => audits.retain(|old| old != name),
                        _ => {}
                    }
                }
            }
            if let [.., Ident(kw), Ident(name), Punct(eq), Ident(func), Group(args), Punct(end)] =
                &tokens[..=i]
            {
                if kw == "let"
                    && eq.as_char() == '='
                    && end.as_char() == ';'
                    && args.delimiter() == Delimiter::Parenthesis
                    && (func == "cap_audit_all" || func == "audit_cap_slots")
                {
                    audits.push(name.clone());
                }
            }
            let [Punct(dot), Ident(field), rest @ ..] = &tokens[i..] else {
                continue;
            };
            if dot.as_char() != '.' || !(field == "slots" || field == "r#slots") {
                continue;
            }
            if matches!(rest, [Group(args), ..] if args.delimiter() == Delimiter::Parenthesis
                && args.stream().is_empty())
            {
                readers += 1;
                continue;
            }
            let receiver = &tokens[..i];
            if matches!(receiver, [.., Ident(name)] if audits.contains(name))
                && !matches!(receiver, [.., Punct(p), _] if p.as_char() == '.')
                && !matches!(receiver, [.., Punct(a), Punct(b), _]
                    if a.as_char() == ':' && b.as_char() == ':')
            {
                continue;
            }
            return Err(dot.span().start().line);
        }
        Ok(readers)
    }

    scan(source.parse().expect("tokenize Rust source"), &[])
}

#[test]
fn handle_namespace_no_bypass_of_wrappers() {
    let source = repo_file("src/syscall/syscall.rs");
    let seen = slot_readers(&source)
        .unwrap_or_else(|line| panic!("syscall.rs:{line}: direct .slots access outside an audit"));
    assert!(seen > 0, "syscall.rs should use the .slots() reader");
}

#[test]
fn slot_guard_distinguishes_readers_and_audit_counts() {
    let source = r#"
        let snapshot = audit_cap_slots(arena, &rows);
        let first = cap_audit_all();
        let mid = cap_audit_all();
        let report = CapAuditReport { slots: snapshot.slots };
        let slots_grew = mid.slots > first.slots;
        handles.slots();
        resources.handles
            .slots /* read only */ ();
    "#;
    assert_eq!(slot_readers(source), Ok(2));
    assert_eq!(slot_readers(r#"log(".slots()"); // handles.slots"#), Ok(0));
    assert_eq!(slot_readers("counter.slots_grew"), Ok(0));
}

#[test]
fn slot_guard_rejects_field_access_even_with_a_valid_reader() {
    for access in [
        "handles.slots",
        "resources.handles.slots[0]",
        "resources.handles . /* bypass */ slots.iter()",
        "let alias = handles; alias.slots",
        "inspect!(handles.r#slots)",
        "let mid = cap_audit_all(); resources.mid.slots",
        "let mid = cap_audit_all(); ns::mid.slots",
        "let mid = cap_audit_all(); let mid = handles; mid.slots",
        "let mid = cap_audit_all(); { let mut mid = handles; mid.slots.clear(); }",
        "{ let mid = cap_audit_all(); } mid.slots",
    ] {
        assert_eq!(
            slot_readers(&format!("handles.slots();\n{access}")),
            Err(2),
            "{access}"
        );
    }
}

#[test]
fn object_publishers_share_the_key_allocator_and_reject_collisions() {
    let syscall = repo_file("src/syscall/syscall.rs");
    let owned = method_body(&syscall, "insert_owned_process_handle");
    assert!(owned.contains("cap::alloc_object_key()"));
    let publish = method_body(&syscall, "publish_encoded_object");
    assert!(publish.contains(".find_by_object("));
    assert!(publish.contains("Err(HandleNamespaceError::Invalid)"));
    assert!(!publish.contains("return Ok(existing)"));
    for (file, create, keys) in [
        ("channel", "create", 2),
        ("compat", "create_with_options_and_rights", 1),
        ("compat", "create_pair", 2),
        ("fifo", "create_pair", 2),
        ("port", "create", 1),
        ("socket", "create_pair", 2),
    ] {
        let source = repo_file(&format!("src/kernel_objects/{file}.rs"));
        assert!(source.contains("use crate::kernel_objects::cap::alloc_object_key;"));
        assert_eq!(
            method_body(&source, create)
                .matches("alloc_object_key()")
                .count(),
            keys,
            "{file}"
        );
    }
}
