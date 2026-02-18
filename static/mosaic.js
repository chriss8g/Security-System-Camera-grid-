function refreshThumbnails() {
  const tiles = document.querySelectorAll("img[data-source-id]");
  tiles.forEach((img) => {
    const sourceId = img.getAttribute("data-source-id");
    if (!sourceId) return;
    const url = `/snapshot?source_id=${encodeURIComponent(sourceId)}&t=${Date.now()}`;
    img.src = url;
  });
}

refreshThumbnails();
setInterval(refreshThumbnails, 5000);
