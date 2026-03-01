import os
import tkinter as tk
from tkinter import filedialog, scrolledtext, messagebox
from mutagen.flac import FLAC
import threading

class MusicRenamerGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Music File Renamer")
        self.root.geometry("700x500")
        self.root.resizable(True, True)

        # Selected folder
        self.selected_folder = tk.StringVar()

        # Header
        header = tk.Label(root, text="Music File Renamer", font=("Arial", 16, "bold"))
        header.pack(pady=10)

        # Folder selection frame
        folder_frame = tk.Frame(root)
        folder_frame.pack(pady=10, padx=20, fill=tk.X)

        tk.Label(folder_frame, text="Selected Folder:").pack(side=tk.LEFT)

        folder_entry = tk.Entry(folder_frame, textvariable=self.selected_folder, state="readonly", width=40)
        folder_entry.pack(side=tk.LEFT, padx=10, fill=tk.X, expand=True)

        browse_btn = tk.Button(folder_frame, text="Browse", command=self.browse_folder, width=10)
        browse_btn.pack(side=tk.LEFT)

        # Rename button
        self.rename_btn = tk.Button(root, text="Rename Files", command=self.start_rename,
                                     bg="#4CAF50", fg="white", font=("Arial", 12, "bold"),
                                     height=2, width=20)
        self.rename_btn.pack(pady=10)

        # Output text area
        tk.Label(root, text="Output:", font=("Arial", 10, "bold")).pack(pady=(10, 0))

        self.output_text = scrolledtext.ScrolledText(root, height=15, width=80,
                                                      font=("Consolas", 9))
        self.output_text.pack(pady=10, padx=20, fill=tk.BOTH, expand=True)

    def browse_folder(self):
        folder = filedialog.askdirectory(title="Select Folder with Music Files")
        if folder:
            self.selected_folder.set(folder)
            self.output_text.delete(1.0, tk.END)
            self.output_text.insert(tk.END, f"Selected folder: {folder}\n")
            self.output_text.insert(tk.END, "Click 'Rename Files' to start renaming.\n")

    def log(self, message):
        self.output_text.insert(tk.END, message + "\n")
        self.output_text.see(tk.END)
        self.root.update_idletasks()

    def rename_files(self, folder):
        try:
            # Change to the selected directory
            original_dir = os.getcwd()
            os.chdir(folder)

            # Get all FLAC files
            files = [f for f in os.listdir('.') if f.endswith('.flac') and not '_merged' in f]

            if not files:
                self.log("No FLAC files found in this folder!")
                os.chdir(original_dir)
                return

            self.log(f"Found {len(files)} FLAC files.\n")

            renamed_count = 0
            errors = []

            for filename in files:
                try:
                    # Read metadata
                    audio = FLAC(filename)

                    # Get track number, artist, and title
                    track_num = audio.get('tracknumber', ['0'])[0]
                    artist = audio.get('artist', ['Unknown Artist'])[0]
                    title = audio.get('title', [os.path.splitext(filename)[0]])[0]

                    # Handle track numbers like "1/12"
                    if '/' in str(track_num):
                        track_num = track_num.split('/')[0]

                    # Format track number with leading zero
                    track_num = str(track_num).zfill(2)

                    # Create new filename
                    new_filename = f"{track_num} - {artist} - {title}.flac"

                    # Remove invalid characters for Windows
                    new_filename = new_filename.replace('/', '-').replace('\\', '-').replace(':', '-').replace('*', '').replace('?', '').replace('"', "'").replace('<', '').replace('>', '').replace('|', '')

                    # Rename if different
                    if filename != new_filename:
                        if os.path.exists(new_filename):
                            self.log(f"SKIP: {filename} (target exists)")
                        else:
                            os.rename(filename, new_filename)
                            self.log(f"✓ {filename} -> {new_filename}")
                            renamed_count += 1
                    else:
                        self.log(f"OK: {filename}")

                except Exception as e:
                    error_msg = f"ERROR: {filename} - {str(e)}"
                    self.log(error_msg)
                    errors.append(error_msg)

            self.log(f"\n{'='*60}")
            self.log(f"COMPLETED: Renamed {renamed_count} files")
            if errors:
                self.log(f"Errors: {len(errors)}")
            self.log(f"{'='*60}")

            # Restore original directory
            os.chdir(original_dir)

            # Show completion message
            messagebox.showinfo("Complete",
                              f"Renaming complete!\n\n{renamed_count} files renamed\n{len(errors)} errors")

        except Exception as e:
            self.log(f"\nFATAL ERROR: {str(e)}")
            messagebox.showerror("Error", f"An error occurred:\n{str(e)}")

        finally:
            self.rename_btn.config(state=tk.NORMAL)

    def start_rename(self):
        folder = self.selected_folder.get()
        if not folder:
            messagebox.showwarning("No Folder", "Please select a folder first!")
            return

        if not os.path.exists(folder):
            messagebox.showerror("Error", "Selected folder does not exist!")
            return

        self.output_text.delete(1.0, tk.END)
        self.rename_btn.config(state=tk.DISABLED)

        # Run in separate thread to keep GUI responsive
        thread = threading.Thread(target=self.rename_files, args=(folder,))
        thread.daemon = True
        thread.start()

if __name__ == "__main__":
    root = tk.Tk()
    app = MusicRenamerGUI(root)
    root.mainloop()
