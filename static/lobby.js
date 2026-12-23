const roomList = document.getElementById("room-list");
const search = document.getElementById("room-search");
const noResults = document.getElementById("no-results");

function filterRooms() {
    const query = search.value.trim().toLowerCase();
    const rooms = roomList.querySelectorAll(".room-row");
    let matches = 0;

    for (const room of rooms) {
        const subject = room.querySelector("h3").textContent.toLowerCase();
        room.hidden = !subject.includes(query);
        room.querySelector("button").disabled = room.hidden;
        if (!room.hidden) matches++;
    }

    noResults.hidden = rooms.length === 0 || matches > 0;
}

search.oninput = filterRooms;

// Uppdatera bara rumslistan så att användaren behåller det som skrivits.
const refreshButton = document.getElementById("refresh-rooms");
const refreshError = document.getElementById("refresh-error");

async function refreshRooms() {
    if (refreshButton.disabled) return;

    refreshButton.disabled = true;
    refreshButton.textContent = "Refreshing…";

    try {
        const response = await fetch(roomList.action);
        if (!response.ok) {
            throw new Error(response.statusText);
        }

        const html = await response.text();
        const parser = new DOMParser();
        const page = parser.parseFromString(html, "text/html");
        const newList = page.getElementById("room-list");

        roomList.replaceChildren(...newList.children);
        filterRooms();
        refreshError.hidden = true;
    } catch {
        refreshError.hidden = false;
    } finally {
        refreshButton.disabled = false;
        refreshButton.textContent = "Refresh";
    }
}

refreshButton.onclick = refreshRooms;

if (window.io) {
    const socket = io({ auth: { lobby: true } });
    socket.on("rooms_updated", refreshRooms);
}
