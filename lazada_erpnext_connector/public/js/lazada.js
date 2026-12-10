var jsElm = document.createElement("script");
    jsElm.type = "application/javascript";
    jsElm.src = "//laz-g-cdn.alicdn.com/sj/securesdk/0.0.3/securesdk_lzd_v1.js";
    jsElm.id = "J_secure_sdk_v2";
    jsElm.setAttribute("data-appkey", "120609")
    
$( document ).ready(function() {
    document.body.appendChild(jsElm);
});
