(function () {
  const sessionKey = "egytraffic.session.v1";
  let session = null;

  try {
    session = JSON.parse(localStorage.getItem(sessionKey));
  } catch {
    session = null;
  }

  const isLoggedIn = Boolean(session?.token && session?.user);

  if (!isLoggedIn) {
    window.location.replace("login.html");
  }
})();