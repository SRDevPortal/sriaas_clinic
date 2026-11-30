// UI convenience only; company_address.py enforces all normal document writes.
frappe.ui.form.on("Address", {
    setup: restrict_company_address,
    refresh: restrict_company_address,
});

function restrict_company_address(frm) {
    const is_admin = frappe.session.user === "Administrator";
    frm.set_df_property("is_your_company_address", "hidden", is_admin ? 0 : 1);
    frm.set_df_property("is_your_company_address", "read_only", is_admin ? 0 : 1);
    if (is_admin) return;

    const is_company = Number(frm.doc.is_your_company_address) === 1 ||
        (frm.doc.links || []).some(row => row.link_doctype === "Company");
    if (is_company) {
        frm.disable_save();
        frm.set_intro(__("Only Administrator can modify company addresses."), "orange");
    }
}
