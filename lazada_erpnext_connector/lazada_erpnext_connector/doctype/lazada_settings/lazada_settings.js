// Copyright (c) 2020, Raaj Tailor and contributors
// For license information, please see license.txt

frappe.ui.form.on('Lazada Settings', {
	// refresh: function(frm) {

	// }
	from_date:function(frm){
		if(frm.doc.from_date && frm.doc.to_date){
			check_date(frm.doc.from_date,frm.doc.to_date)
		}
		
	},
	to_date:function(frm){
		if(frm.doc.from_date && frm.doc.to_date){
			check_date(frm.doc.from_date,frm.doc.to_date)
		}
	},
	authorize_lazada:function(frm){
		var state = new_oauth_state();
		return frappe.call({
			method: "lazada_erpnext_connector.lazada_erpnext_connector.doctype.lazada_settings.lazada_settings.start_lazada_authorization",
			args: { state: state }
		}).then(function() {
			var auth_url = "https://auth.lazada.com/oauth/authorize?response_type=code&force_auth=true"
				+ "&redirect_uri=" + encodeURIComponent(frm.doc.callback_url || "")
				+ "&client_id=" + encodeURIComponent(frm.doc.api_key || "")
				+ "&state=" + encodeURIComponent(state);
			window.open(auth_url);
		});
	}
});

function new_oauth_state(){
	var bytes = new Uint8Array(32);
	var cryptoObj = window.crypto || window.msCrypto;
	if (cryptoObj && cryptoObj.getRandomValues) {
		cryptoObj.getRandomValues(bytes);
	} else {
		for (var i = 0; i < bytes.length; i++) {
			bytes[i] = Math.floor(Math.random() * 256);
		}
	}
	return Array.prototype.map.call(bytes, function(b) {
		return ("0" + b.toString(16)).slice(-2);
	}).join("");
}

function check_date(from_date,to_date){
	if(from_date > to_date){
		frappe.throw("Please Enter Correct <b>From Date</b> and <b>To Date</b>!")
	}
}
