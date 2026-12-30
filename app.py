"""Streamlit frontend for campaign Markdown records and document prompts."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent
MARKDOWN_DIR = PROJECT_ROOT / "data" / "markdown_files"
BACKUP_DIR = PROJECT_ROOT.parent / f"{PROJECT_ROOT.name}-markdown-backups"

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(PROJECT_ROOT / "in-game") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "in-game"))

from ai_client import AIClient  # noqa: E402
from runtime import format_operation_for_user, run_operation  # noqa: E402


st.set_page_config(
    page_title="Campaign records",
    page_icon=":material/menu_book:",
    layout="wide",
)


def document_paths() -> list[Path]:
    MARKDOWN_DIR.mkdir(parents=True, exist_ok=True)
    return sorted(
        (path for path in MARKDOWN_DIR.rglob("*") if path.is_file()),
        key=lambda path: path.relative_to(MARKDOWN_DIR).as_posix().casefold(),
    )


def relative_name(path: Path) -> str:
    return path.relative_to(MARKDOWN_DIR).as_posix()


def read_document(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def save_document(path: Path, content: str) -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup_name = f"{stamp}-{relative_name(path).replace('/', '__')}"
    backup = BACKUP_DIR / backup_name
    shutil.copy2(path, backup)

    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
        temporary.write(content)
        temporary_path = Path(temporary.name)
    try:
        os.replace(temporary_path, path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()
    return backup


def load_editor_document(selected_name: str) -> None:
    path = MARKDOWN_DIR / selected_name
    content = read_document(path)
    st.session_state.editor_file_loaded = selected_name
    st.session_state.editor_text = content
    st.session_state.editor_base = content


def build_document_prompt(selected_names: list[str], instruction: str, prompt: str) -> str:
    sections: list[str] = []
    if instruction.strip():
        sections.append(f"Instruction:\n{instruction.strip()}")
    if prompt.strip():
        sections.append(f"User request:\n{prompt.strip()}")
    for name in selected_names:
        path = MARKDOWN_DIR / name
        sections.append(f"Document: {name}\n---\n{read_document(path)}\n---")
    return "\n\n".join(sections)


st.title("Campaign records")
st.caption("Read and edit the Markdown records, or send selected documents to the configured AI model.")

paths = document_paths()
if not paths:
    st.warning("No files exist in data/markdown_files yet.", icon=":material/folder_off:")
    st.stop()

file_names = [relative_name(path) for path in paths]

with st.sidebar:
    st.header("Record files")
    st.caption(f"{len(file_names)} file{'s' if len(file_names) != 1 else ''} available")
    st.write("Edits are saved directly to `data/markdown_files`.")
    st.caption("A backup is made outside the project before every save.")

edit_tab, prompt_tab, controller_tab = st.tabs([
    "Edit records",
    "Send documents to AI",
    "Head Controller",
])

with edit_tab:
    st.subheader("Edit a record file")
    selected_name = st.selectbox(
        "Choose a file",
        file_names,
        key="editor_file",
        help="Every text file in data/markdown_files is available here.",
    )

    if st.session_state.get("editor_file_loaded") != selected_name:
        load_editor_document(selected_name)

    selected_path = MARKDOWN_DIR / selected_name
    st.caption(f"Path: data/markdown_files/{selected_name}")

    edited_content = st.text_area(
        "File contents",
        key="editor_text",
        height=560,
        label_visibility="collapsed",
    )

    disk_content = read_document(selected_path)
    has_external_change = disk_content != st.session_state.get("editor_base", disk_content)
    if has_external_change:
        st.warning(
            "This file changed outside the app after you opened it. Reload it before saving, or enable the override below.",
            icon=":material/warning:",
        )
        override = st.checkbox("I understand and want to overwrite the newer file", key="editor_override")
    else:
        override = False

    with st.container(horizontal=True):
        save_clicked = st.button("Save changes", type="primary", icon=":material/save:")
        reload_clicked = st.button("Reload from disk", icon=":material/refresh:")

    if reload_clicked:
        load_editor_document(selected_name)
        st.rerun()

    if save_clicked:
        if has_external_change and not override:
            st.error("The file was not saved. Reload it or confirm the override first.")
        elif edited_content == disk_content:
            st.info("No changes to save.")
        else:
            backup = save_document(selected_path, edited_content)
            st.session_state.editor_base = edited_content
            st.success(f"Saved {selected_name}. Backup: {backup.name}", icon=":material/check_circle:")

    with st.expander("Preview", icon=":material/visibility:"):
        st.markdown(edited_content)

with prompt_tab:
    st.subheader("Send documents as a prompt")
    st.write("Choose one or more record files, add a request, and send the combined text to the model configured in `.env`.")

    prompt_files = st.multiselect(
        "Documents to include",
        file_names,
        default=file_names[:1],
        help="The selected files are included in the user prompt in the order shown.",
    )
    instruction = st.text_area(
        "Optional instruction",
        placeholder="Example: Compare these records and list unresolved conflicts.",
        height=100,
    )
    user_prompt = st.text_area(
        "Your request",
        placeholder="What should the model do with these documents?",
        height=140,
    )

    with st.expander("Advanced model options", icon=":material/tune:"):
        model_override = st.text_input(
            "Model override",
            placeholder="Leave blank to use the model from .env",
            help="Optional. This does not change .env.",
        ).strip()
        max_tokens = st.number_input("Maximum response tokens", min_value=128, max_value=8192, value=2000, step=128)

    assembled_prompt = build_document_prompt(prompt_files, instruction, user_prompt) if prompt_files else ""
    st.caption(f"Prompt size: {len(assembled_prompt):,} characters")

    send_clicked = st.button("Send to AI", type="primary", icon=":material/send:")
    if send_clicked:
        if not prompt_files:
            st.error("Choose at least one document first.")
        elif not user_prompt.strip():
            st.error("Write a request for the model first.")
        else:
            try:
                with st.spinner("Sending the selected documents..."):
                    response = AIClient().call(
                        instruction.strip() or None,
                        assembled_prompt,
                        model=model_override or None,
                        max_tokens=int(max_tokens),
                    )
                st.session_state.last_ai_response = response
                st.success("The model replied.", icon=":material/check_circle:")
            except Exception as exc:
                st.error(f"The request failed: {type(exc).__name__}: {exc}", icon=":material/error:")

    if st.session_state.get("last_ai_response"):
        st.subheader("Model response")
        st.code(st.session_state.last_ai_response, language="text")

with controller_tab:
    st.subheader("Head Game Controller")
    st.write(
        "Send an instruction in braces or an ordinary in-game action. "
        "The Head Controller checks live records and chooses registered scripts."
    )
    controller_request = st.text_area(
        "Instruction or in-game action",
        placeholder="{show the current saved state}\n\nor\nthe player checks the nearby room",
        height=140,
    )
    run_read_only = st.checkbox(
        "Run read-only checks automatically",
        value=True,
        help="Writing scripts are never run automatically by the Head Controller.",
    )
    controller_clicked = st.button("Ask the Head Controller", type="primary", icon=":material/account_tree:")
    if controller_clicked:
        if not controller_request.strip():
            st.error("Enter an instruction or in-game action first.")
        else:
            try:
                with st.spinner("The Head Controller is checking the live state..."):
                    runtime_result = run_operation(controller_request, run=run_read_only)
                st.session_state.last_controller_response = format_operation_for_user(runtime_result)
            except Exception as exc:
                st.error(f"The Head Controller could not complete the request: {type(exc).__name__}: {exc}")

    if st.session_state.get("last_controller_response"):
        st.subheader("Controller response")
        st.code(st.session_state.last_controller_response, language="text")
